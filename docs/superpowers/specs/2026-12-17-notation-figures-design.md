# Notation figures

**Why:** Music books keep their teaching in figures. *The Jazz Piano Book* (`97139d`) has 564 notation images, and the EPUB gives each the alt text "Image". mnemo drops every `<img>`, so a chunk holds only "Figure 7-2" where Levine's left-hand voicings are. An agent working in `~/Code/synth/lofi` could turn those voicings into the firmware's interval tables and voice-leading tests, but it can't read them through mnemo today. The same gap covers drum grids (*260 Drum Machine Patterns*) and any book that teaches by picture.

**Goal:** an agent can find a book's figures by search, read each one's notes as text, check them against the image, and save a transcription that survives reindexing.

**Non-goals:**
- PDF and DOCX figures. EPUB only for now; the `figures` table and tools don't assume EPUB, so the others can follow.
- mnemo calling a model. Transcription is done by the agent, as summaries are (see Approaches).
- Classic optical music recognition, MusicXML or MIDI export.
- Transcribing diagrams and photos. They are classified and described in a line, nothing more.
- SVG figures. Raster images only (JPEG, PNG, GIF).

**Anti-goals:**
- A wrong note presented as certain. Every transcribed chord carries a confidence, and low-confidence chords say so in the searchable text.
- A transcription lost to `mnemo reindex`.
- Saved summaries or reading positions pointing at the wrong text because chunks were renumbered. Going stale, and saying so, is acceptable.
- Notes filled in from what a chord symbol usually means instead of what is printed.

## Evidence

Tested on chapters 3 and 7 of *The Jazz Piano Book* (26 figures and a photo). Fresh Opus 5.5 agents read the images blind, without the book's prose. They were scored against an answer key written from the prose before any result was read.

| Input | Simple figures | Dense figures (24 pinned checks) |
|---|---|---|
| Raw 700 px image | all correct | 19 of 24 |
| Each row of music cropped and enlarged 3×, notation reminders in the prompt | — | 24 of 24 |
| Same, with pitch labels drawn on every staff line | — | 23 of 24 |

- Every miss on raw images was a chord the reader itself marked uncertain.
- The errors came from:
  - noteheads side by side (a second) read as a third;
  - ledger lines between the staves;
  - an accidental not carried to the end of the bar;
  - a pull toward the note a chord symbol suggests.
- Pitch labels added nothing, so this design crops and enlarges and leaves labels out.
- One run per arm and one model: the result holds for Opus 5.5 on these scans.

## Approaches

- **The agent transcribes, as with summaries (picked).** Ingest caches each image and stores a placeholder chunk. mnemo serves each figure cut into enlarged rows. A plugin skill has the agent read and save the transcription, which updates the chunk in place. mnemo makes no model call and needs no new key. This is the setup the evidence measures. It runs when asked, one book at a time.
- **mnemo transcribes at ingest** through a vision model on an OpenAI-compatible endpoint, like embeddings. It's automatic, but it would add mnemo's first generation dependency, a key, a per-book cost and slower ingests, and the cheaper model would need its own accuracy test.
- **Only serve images on request, never save text.** It's cheapest, but search can't find what is in a figure, and every agent re-reads the same image.

## Design

### Scope: every EPUB (decided)

Figure extraction runs on every EPUB, with no per-book switch: every book's figures become findable without asking.

- Existing books change only when they are next ingested or reindexed. Nothing runs at upgrade.
- On reindex, an illustrated book gains a chunk per figure, and its figure markers leave the prose chunks. Its chunk boundaries and sequence numbers shift from the first figure on.
- Saved summaries and overviews on illustrated books go stale through their fingerprints. Reading positions go stale where their through-chunk changed. Nothing points at the wrong text silently.
  - In this library that hits *How to Make a Noise* and *Becoming a Synthesizer Wizard*, whose outlines will need re-summarizing.
- The `reindex` report says how many figures each book gained and how many of its summaries went stale, so the cost is visible when it happens.
- The image cache grows with every illustrated book (about 20 MB for *The Jazz Piano Book*). Placeholders add one short embedding each.
- The 5.7.0 release notes (PR description and README) say all of this, and recommend reindexing books with saved outlines only when the figures are wanted.

### Ingest: one placeholder chunk per figure

- The EPUB extractor emits a new `FIGURE` block for each raster `<img>` in body content, at its place in reading order.
  - Skip the cover and images whose stored size is under 64 px on either side (rules, bullets, ornaments).
- **Finding images.** Today an `<img>` inside a `<p>` is lost through `get_text`. The extractor must look for `<img>` in each element it walks: flush the buffered text (`current_text_parts`) at the image, emit the `FIGURE` block, then carry on with the text after it.
- **Label.** "Before" and "after" mean sibling HTML elements, not blocks: the extractor buffers runs of `<p>` into one TEXT block.
  - Use the nearest figure marker in the two elements before the image's element: class `figure`, or text matching `^(Figure|Fig\.|Example|Plate)\s+[\w.-]+`.
  - Otherwise use a caption in the next element (class `caption`, or a `<figcaption>`).
  - Otherwise the label is "Image N", numbered within the section.
  - In *The Jazz Piano Book*, `<p class="figure"><strong>Figure 3-2</strong></p>` precedes each image, and the photo on page 48 has `<p class="caption">`.
  - A marker or caption used as a label is removed from the buffered text, so it doesn't appear twice.
- New `ContentType` values: `FIGURE` (placeholder, diagram or photo) and `NOTATION` (a saved music transcription).
- **One chunk per figure, always.** These are not "like tables": the chunker folds tiny atomic blocks (under `_TINY_ATOMIC_TOKENS`, or one line) into the text around them, and joins a short prose lead-in (`_LEAD_IN_TOKENS`) to a large one.
  - Add a rule that `FIGURE` and `NOTATION` blocks are never split, never folded, and never take a lead-in, whatever their size.
  - Both the in-place update and the reindex carry-over depend on a figure owning exactly one chunk.
  - They link prev/next as usual.
- **Placeholder text:** `Figure 7-2 [figure, not yet transcribed]`, plus the caption text when there is one. Placeholders are embedded like any chunk.
- **Context: the sentences that cite it and the sentence that follows it.** For a "Figure N" (or "Fig. N") label, ingest collects the book's TEXT sentences that cite it (`fig`, `fig.` or `figure` then the number, not followed by a digit or `-digit`). For every figure it then adds the first sentence of the first TEXT block after the figure: within the next two blocks, in the same section, and none if another figure comes first. The images of one figure share the sentence after the last of them; a repeated image takes its first occurrence's context. Citing sentences come first; the whole is de-duplicated and capped at 600 characters on a sentence boundary. It is stored in `figures.context` and ends the figure's chunk as `In the text: <sentences>`, placeholder or transcribed; `rendered` and the `get_figure` header never carry it. It is refreshed on every reindex. (A semantic-search experiment found 6/8 queries in the top five without it, 7/8 with citing sentences, 8/8 with the following sentence too.)
- **Image cache.** Ingest writes each image to `~/.mnemo/figures/<book_id>/<sha256>.<ext>`.
  - The book's `file_path` points into iCloud and can move or be evicted, so `get_figure` must not depend on it.
  - Removing a book (`remove_book`) deletes its directory.
  - On reindex, `replaces` includes the book's own id (`_reindex_plan` always adds it). Only ids other than the surviving one lose their directories.

### Storage: the `figures` table (migration 012)

| Column | Holds |
|---|---|
| `id` | UUID |
| `book_id` | FK to `books`, `ON DELETE CASCADE` |
| `href` | the image's path inside the EPUB, e.g. `OEBPS/html/graphics/042fig01.jpg`: the stable key across reindexes |
| `image_hash`, `width`, `height`, `media_type` | |
| `label`, `section_path` (JSON) | |
| `sequence` | the chunk the figure lives in; rewritten on every ingest |
| `kind` | `unknown`, `notation`, `diagram`, `photo` or `other` |
| `transcription` | JSON, nullable; notation only, schema below |
| `rendered` | the searchable text written into the chunk, before its `In the text:` line |
| `caption`, `context` | the printed caption; the sentences that cite the figure and the one after it (migration 013) |
| `confidence` | `high`, `medium` or `low`: the lowest of the events, or the agent's call for diagrams and photos |
| `transcribed_by`, `prompt_version`, `transcribed_at` | supplied by the agent and the skill |
| `stale` | 1 when a reindex finds a different image at the same `href` |

- Unique on `(book_id, href)`. An image used twice in one book is one figure; the second use gets a chunk that repeats the first's text.
- A new migration, never an edit to a shipped one, and a fresh schema must match a migrated legacy one (the `migrations` gate).

### Reindex keeps transcriptions

`store_book` deletes every book in `replaces`, including the book being reindexed, then adds it back. With `ON DELETE CASCADE`, that deletes its `figures` rows in the same transaction. It also chunks before it opens the database. So:

1. Before chunking, `store_book` reads the `figures` rows of every id in `replaces` and keeps them in memory.
2. Byte-twins are identical files, so their rows share hrefs. Per href, keep the row that has a transcription; if both do, keep the newer `transcribed_at`. *(Builder's call, settled here.)*
3. The chunker receives the kept rows keyed by href. For each `FIGURE` block whose href has a row:
   - **Same `image_hash` with a transcription:** emit the saved `rendered` text with the saved content type, not a placeholder, with the freshly collected `In the text:` line.
   - **Different hash:** emit a placeholder, keep the old transcription, and set `stale = 1`. `list_figures` reports it.
4. After `book_repo.add`, reinsert the kept rows under the surviving id, with the same figure ids (a skill run in progress holds them), and with `sequence` updated.
5. Rows whose href no longer appears are dropped, and their cached files deleted after the commit.

Summaries can be repointed after the delete because they have no foreign key. Figures can't, which is why they are captured first.

### Saving a transcription updates the chunk in place

- `save_figure_transcription` writes the row, then rewrites that figure's chunk:
  - `content` becomes `rendered`, plus the `In the text:` line when the figure has a context;
  - `content_type` becomes `NOTATION` for notation, `FIGURE` otherwise;
  - `token_count` is recounted;
  - the FTS row is updated and the chunk's vector replaced.
- Sequence numbers never change.
- Summaries whose range covers the chunk turn stale through their `content_fingerprint`. That is correct: their text changed. A reading position goes stale only if this chunk is its through-chunk (`through_fingerprint` covers one chunk).
- **Replacing a vector needs a new operation.** The backend has only `add` and `delete_by_book`, and calls go through the worker subprocess. Add `delete_ids(ids)` to the `VectorBackend` protocol, the store and the worker; then delete the chunk's vector and add the new one.
- When no embedding endpoint is configured, the row and chunk are saved, and the vector is left for the next `reindex`, as ingest does without embeddings.

### Rows: cropping and enlarging (`mnemo/figures/rows.py`)

`figure_rows(image) -> list[PNG]` produces what `get_figure` serves.

**What the test did, and didn't, do.** The test tool (`guides.py`) enlarged the image 3× first and then ran steps 1, 2 and the crop in step 4. A person supplied each figure's staff layout ("TB" for a grand staff), which grouped the staves into systems, and set the 20% retry by hand where needed. Detection then found the right staves in all 25 notation figures. Step 3's automatic grouping, the automatic retry and step 5's fallback are new and untested; the acceptance run is their test.

1. Enlarge 3× with Lanczos. Find staff-line rows: a pixel row whose longest dark run (luminance < 140) exceeds 45% of the width. Merge rows within 3 px into one line.
2. A staff is 5 consecutive lines with spacing within 15% of their mean, and a mean of at least 8 px. If fewer staves are found than the image's height suggests, or none, retry at 20% (short final rows, narrow staves).
3. Group staves into systems: a staff joins the previous one when a dark column (a barline or brace) spans the gap between them.
   - When the test is unsure, crop one staff at a time instead. A grand staff split in two is still readable; two systems merged into one crop are not.
4. Crop each system from 12 half-spaces above its top line to 9 below its bottom line.
5. With no staff found, serve the whole image.
6. Serve every image at no more than 1568 px on its long edge, scaling down if needed.
   - The test fed images through Claude Code's Read tool, and `get_figure` goes through an MCP client. Capping at the size the Claude API resizes to anyway means both paths deliver the same pixels.
   - The acceptance run goes through `get_figure` itself, so it checks this. *(Settled here.)*

- Pillow becomes a direct dependency. It is in `uv.lock` today only through other packages; run `uv lock` after adding it.
- Thresholds and the grouping test are the builder's to tune. Keep 3× and the 1568 px cap, and draw no pitch labels.

### MCP tools (`mcp/tools_figures.py`)

- **`list_figures(book_id, kind=None, status=None, section=None)`** returns a markdown table: figure id, label, sequence, section, kind, status, confidence.
  - Status is `untranscribed`, `transcribed` or `stale`.
  - A summary line gives counts by kind and status, so the skill can plan.
- **`get_figure(book_id, label | figure_id)`** returns a text header, then the full image, then one image per row (FastMCP `Image`).
  - The header holds the figure id, label, section, sequence, kind, status and the saved transcription if any.
  - It deliberately leaves out the surrounding prose, to match the tested setup and keep the reader from filling notes in from the text.
  - An ambiguous label (two "Image 3"s) returns an error listing the matches with their ids.
- **`save_figure_transcription(book_id, figure_id, kind, description, transcription=None, confidence, transcribed_by, prompt_version)`**:
  - Notation requires `transcription`, validated by pydantic against the schema below; other kinds require only `description`.
  - It renders the text, updates the row and the chunk, and returns one confirmation line or `Error: …`.
- **`search_books`** accepts `content_type="notation"` and `"figure"`, and `get_book_chunks` shows these chunks like any other.

### Transcription schema

```json
{
  "staves": [{"clef": "treble", "key_signature": "2 sharps", "time_signature": "4/4"}],
  "events": [
    {"bar": 1, "symbol": "D-7",
     "melody": ["A5", "G5"],
     "chord_notes": ["F3", "A3", "C4", "E4"],
     "degrees": ["3", "5", "7", "9"], "degrees_source": "printed",
     "labels": ["little finger: 3rd"],
     "confidence": "high",
     "unreadable": null}
  ]
}
```

- Notes are scientific pitch names with middle C = C4, matching `^[A-G](#|##|b|bb)?-?\d$`, with key signature and accidentals already applied. `chord_notes` runs bottom to top.
- `degrees` is optional:
  - `"printed"` when the figure prints them (Figures 7-2 to 7-6 do);
  - `"derived"` when the agent works them out from the symbol;
  - absent otherwise. mnemo doesn't parse chord symbols.
- `bar` counts from the first full bar, with a pickup as bar 0. An `ending` of 1 or 2 is allowed.

### Rendered text

What search and `get_book_chunks` see for Figure 7-2:

```
Figure 7-2 [notation: bass clef, C major; confidence high]
D-7: F3 A3 C4 E4 (3 5 7 9, printed)
G7: F3 A3 B3 E4 (7 9 3 13, printed)
CΔ: E3 G3 A3 D4 (3 5 6 9, printed)
Labels: 7th comes down a 1/2 step; little finger: 3rd, 7th, 3rd
```

- One line per event, and melody notes after the chord as `melody A5 G5`.
- Low-confidence events end with `(uncertain: <unreadable text>)`.
- A diagram or photo renders as `Figure 3-3 [diagram] Cycle of fifths: C F Bb Eb Ab Db Gb B E A D G.` or `Image 1 [photo] Bill Evans and Tony Bennett at the piano.`
- The chunk adds a last line, `In the text: <the book's sentences that cite the figure and the one after it>`, when there are any. `rendered` stops before it.

### Plugin skill: `mnemo:transcribe-figures`

`plugin/skills/transcribe-figures/SKILL.md`, alongside the existing three skills.

- **Triggers:** "transcribe the figures in …", "read the music examples in …", or a search that lands on an untranscribed notation placeholder in a book the user is working with.
- **Workflow:**
  1. Run `list_figures` and say how many figures there are, by kind and status.
  2. Confirm the scope with the user (whole book, or chosen chapters) before starting, because a book can hold hundreds.
  3. For each figure, call `get_figure`, classify it, and transcribe the notation from the rows.
  4. Save each figure as it is done, so an interrupted run keeps its work.
- **Reading rules, from the test:**
  - Report what is printed, never what the symbol suggests.
  - Two noteheads side by side are a second.
  - An accidental lasts to the end of the bar.
  - Apply the key signature.
  - Read each note against the staff it belongs to.
  - Mark what can't be placed as unreadable, and grade confidence honestly.
- `prompt_version` is a string the skill states in its body, e.g. "Pass `prompt_version: transcribe-figures/1`". No existing skill has a version field. Raise the number when the reading rules change, so transcriptions made under the old rules can be found.
- Whether to fan out to subagents for large books is the skill's call; the tools don't assume either.

## Testing

- **Extractor:** a fixture EPUB with figure markers, a caption-only image, an unlabelled image, a tiny ornament and a cover.
  - It checks labels, order, skips, and that marker text isn't duplicated.
- **Rows:** synthetic images drawn with Pillow (one staff, a grand staff, two systems, a short last row, no staff) give the expected crop count and bounds.
- **Migration:** the `migrations` gate (legacy migrated equals fresh), plus cascade on book delete.
- **Reindex:**
  - a saved transcription survives `reindex --book`;
  - a changed image marks it stale;
  - a removed image drops its row and cached file;
  - byte-twins merge to one row per href, keeping the transcribed or newer one;
  - figure ids are the same after reindex.
- **Reindex report:** a book that gains figures reports the count and its newly stale summaries.
- **Save:**
  - sequence numbers are unchanged;
  - FTS finds a note name;
  - the vector is replaced, using the fake embedder;
  - an overlapping summary turns stale;
  - invalid notes are rejected with `Error:`.
- **Acceptance (manual, run once before merge):** ingest *The Jazz Piano Book* again, and run the skill on chapters 3 and 7 through `get_figure`.
  - It should match the answer key at least as well as the test did: all simple figures, and 23 of the 24 dense-figure checks or better.
  - A misgrouped figure counts against the bar.
  - The book isn't in the repo, so this can't run in CI.
  - The answer key is derived from a copyrighted book and isn't committed. The key and the scoring script are kept with the operator, and the result goes in the PR description. *(Settled here.)*
  - The test's scoring script reads the test's own output format, so port it to the transcription schema first.

## Version

5.7.0, a new backward-compatible feature. Bump `pyproject.toml` and `plugin/.claude-plugin/plugin.json` together and run `uv lock`. Under Saffron, leave the version to the operator.

## Left to the builder

- Staff-detection thresholds and the system-grouping test.
- The 64 px ornament cutoff.
- Cache file naming beyond the hash.
- `list_figures` column order and wording.
- The rendered-text punctuation.
- How the skill batches a large book.
