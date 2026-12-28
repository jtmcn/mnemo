# Drum grids: saving step-sequencer patterns as data

Status: draft for approval. Builds on `2026-12-17-notation-figures-design.md` (shipped in 5.7.0).

## Why

*260 Drum Machine Patterns* prints each pattern twice: a drum staff and a 16-step grid of instruments × steps. The grid is exact and machine-ready, and an agent in `~/Code/synth` wants it as data it can load, not prose.

A blind test on three pages (Bossa 4–6, Pop 1–3, Ska Break 1–3) read all 171 hits correctly against a key taken from the page pixels. Reading is solved. Saving is not: the notation schema demands pitches (`F3`), a key, and bar-numbered events, none of which a drum hit has. Today the only honest save is a `diagram` with the grid as free text, which nothing validates and a consumer must parse.

## Goals

- A transcriber can save each grid on a figure as structured data that mnemo validates.
- Search finds the patterns by name and style, and the `notation` content-type filter includes them.
- The synth agent gets the grid back as JSON from `get_figure`.

## Non-goals

- Mapping printed labels (`BD`, `CPS`) to drum names or MIDI notes. The book's legend varies; the consumer maps.
- Velocity, swing, flam (added in 5.9.0 as `flams` on a row), or per-step accent values. Accent is whatever row the book prints (here `AC`).
- Melodic step sequences (pitch per step). A different shape; add it when a book needs it.
- Fixing the row cutter so every pattern gets an enlarged strip. The test read the uncovered patterns correctly from the whole page; revisit if accuracy drops.
- Any migration. `figures.kind` is free text and `figures.transcription` is JSON.

## Approaches

1. **A new savable kind, `drum_grid`, with its own schema (recommended).** Validation fits the data exactly; notation's pitch rules stay untouched; one figure carries a list of grids because a page prints three patterns.
2. **An optional `grids` field on the notation transcription.** Reuses the kind, but notation would have to relax `events` (min 1) and every notation rule would need a "unless grids" exception. Muddier for both.
3. **No code: save as `diagram` with grid text.** Works today, but unvalidated and the consumer parses prose. This is the fallback if the design is declined.

## Design (approach 1)

### Schema (`mnemo/figures/drum_grid.py`)

```json
{
  "grids": [
    {
      "name": "Bossa: 4",
      "style": "Bossa Nova",
      "time_signature": "4/4",
      "steps": 16,
      "rows": [
        {"instrument": "CY", "hits": [1, 3, 5, 7, 9, 11, 13, 15]},
        {"instrument": "CH", "hits": [5, 13]},
        {"instrument": "RS", "hits": [4, 7, 11, 12, 15]},
        {"instrument": "BD", "hits": [1, 7, 9, 15]}
      ],
      "confidence": "high",
      "unsure": []
    }
  ]
}
```

- `grids`: at least one, in page order.
- `name`: as printed. `style`: optional, as printed on the page or its section.
- `time_signature`: optional, `^\d+/\d+$`, given only when printed. `steps`: 1–64.
- `rows`: at least one; `instrument` is the printed row label, non-empty, unique within the grid; `hits` are step numbers in 1..`steps`, stored sorted and de-duplicated. Rows with no hits are left out. `flams` (added in 5.9.0) is optional: steps that are also in `hits`, stored sorted and de-duplicated. Rows saved before 5.9.0 have no `flams` key, meaning none were recorded.
- `confidence` per grid; `unsure` lists doubtful cells as `"BD 9"`, and a flam only the staff shows as `"SD 9 flam"`. The figure's confidence is the lowest grid's unless the caller passes one.

### Saving

- `SavableKind` and `FigureKind` gain `drum_grid`. `_validated` parses `DrumGridTranscription` for it and returns the same structured error message on failure.
- The chunk's content type is `notation`, so `content_type="notation"` search covers drum grids. No new content type.
- `description` is optional for `drum_grid` (the names carry it).

### Rendered text

```
Image 5 [drum grid; confidence high]
Bossa: 4 (Bossa Nova, 4/4, 16 steps)
  CY: 1 3 5 7 9 11 13 15
  CH: 5 13
  RS: 4 7 11 12 15
  BD: 1 7 9 15
```

One block per grid; `(unsure: BD 9)` ends a grid's heading line when set. A row with flams ends with them: `SD: 5 9 13 (flam: 9)`. The `In the text:` context line follows as for every figure.

### `get_figure`

For a saved figure with structured data (`notation` or `drum_grid`), the header adds the stored JSON after the rendered text, so a consumer reads data without parsing. A saved figure already shows its rendered text, so this exposes nothing new to a re-reader.

### Skill (`transcribe-figures`, prompt version 2; 3 since 5.9.0)

A short "Drum grids" section, from the test:

- Save a page with step grids as `drum_grid`, one grid per pattern, in page order.
- Identify rows by position and the printed arrows; small stencil labels blur (`SD` and `BD` both read as "8D").
- Count long runs cell by cell against the step numbers.
- Cross-check each grid against its drum staff when there is one; mark disagreements in `unsure`.
- List flams the grid marks in `flams`; put one only the staff shows in `unsure` as `"SD 9 flam"` (version 3).
- Use the enlarged strips when they cover the grid; otherwise read the whole page and grade confidence accordingly.

## Testing

- Schema: a valid grid; hits out of range, zero steps, duplicate instrument, bad time signature, empty rows each rejected with a readable error; hits sorted and de-duplicated.
- Save: `drum_grid` sets content type `notation`, renders as above, figure confidence is the lowest grid's; a re-save overwrites.
- Search: a `notation`-filtered keyword search finds "Bossa: 4" by name.
- `get_figure`: header carries the JSON for `drum_grid` and `notation`, not for `diagram`.
- Reindex carries a `drum_grid` transcription over like any other.
- Acceptance: reindex a copy of *260 Drum Machine Patterns*, transcribe the same three pages through the real tools, and score them against the pixel key (171 hits).

## Version

5.8.0 (new kind, backward-compatible). `plugin.json` matches; `uv lock` after the bump.

## Left to the builder

Module layout inside `mnemo/figures/`, error wording, and the exact `get_figure` JSON formatting.
