# Drum Grids Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A transcriber can save step-sequencer drum grids as a validated `drum_grid` figure kind that search treats as notation and `get_figure` returns as JSON.

**Architecture:** A new pydantic schema in `mnemo/figures/drum_grid.py`; `drum_grid` joins `FigureKind`/`SavableKind`; `figure_service._validated` and `render_text` dispatch on it; one helper maps a figure kind to its chunk content type and is used by both save and reindex carry-over. No migration: `figures.kind` is TEXT and `figures.transcription` is JSON.

**Tech Stack:** Python 3.13, pydantic 2, SQLite/FTS5, FastMCP, pytest, uv.

**Spec:** `docs/superpowers/specs/2026-12-18-drum-grids-design.md`

## Global Constraints

- Kind name is exactly `drum_grid`. Its chunk content type is `notation`; no new `ContentType`.
- Schema fields exactly: `grids[]` → `name`, `style` (optional), `time_signature` (`^\d+/\d+$`), `steps` (1–64), `rows[]` → `instrument`, `hits`; `confidence`; `unsure` (list of strings like `"BD 9"`).
- Rendered heading for a grid: `<name> (<style>, <time_signature>, <steps> steps)`, style omitted when absent, ` (unsure: BD 9, SD 3)` appended when `unsure` is non-empty; rows indented two spaces as `CY: 1 3 5`.
- Figure confidence is the lowest grid's unless the caller passes one.
- No migration. Version 5.8.0 in `pyproject.toml`, `plugin/.claude-plugin/plugin.json` and CLAUDE.md's "Current version"; run `uv lock` after the bump.
- Skill prompt version becomes `transcribe-figures/2`.
- Gates, each read from its own unpiped output: `uv run ruff format --check src/ tests/`, `uv run ruff check src/ tests/`, `uv run mypy src/`, `uv run pytest -m "not integration"`, `python3 .saffron/gates/migrations`. No skips, no `noqa`, no `type: ignore`.
- Comments 1–2 lines, only the non-obvious why. Commits `feat:`/`docs:` with no co-author trailer. Never open `~/.mnemo`; tests use temp DBs.

## Review Focus

1. Reindex after a `drum_grid` save must keep the chunk's content type `notation` (carry-over currently tests `kind == "notation"`): pinned in Task 2.
2. A `drum_grid` save with a notation-shaped body (`staves`/`events`, no `grids`) must fail with a message naming `grids`, not save an empty figure: pinned in Task 2.
3. Agent-written JSON: hits as strings (`"5"`) coerce; `0`, `17` on a 16-step grid, or a negative are rejected; duplicates are de-duplicated, not rejected: pinned in Task 1.
4. Instrument labels with surrounding spaces (`" BD "`) are stripped, and then `"BD"` twice in one grid is rejected: pinned in Task 1.
5. `list_figures(kind="drum_grid")` filters and its summary counts the kind: pinned in Task 3.

---

### Task 1: Drum-grid schema

**Files:**
- Create: `src/mnemo/figures/drum_grid.py`
- Test: `tests/test_drum_grid.py`

**Interfaces:**
- Produces: `GridRow(instrument: str, hits: list[int])`, `DrumGrid(name: str, style: str | None = None, time_signature: str, steps: int, rows: list[GridRow], confidence: Confidence, unsure: list[str] = [])`, `DrumGridTranscription(grids: list[DrumGrid])`, `lowest_grid_confidence(t: DrumGridTranscription) -> Confidence`.

- [ ] **Step 1: Write the failing tests** in `tests/test_drum_grid.py`, using the spec's Bossa 4 example as the valid fixture:
  - `test_valid_grid_parses`: model_validate of the spec JSON succeeds; `rows[3].hits == [1, 7, 9, 15]`.
  - `test_hits_sorted_and_deduplicated`: `hits=[9, 1, 9, "5"]` → `[1, 5, 9]`.
  - `test_hit_out_of_range_rejected` (parametrize `0`, `17`, `-1` with `steps=16`): `ValidationError` whose message contains `"step"`.
  - `test_steps_bounds` (parametrize `0`, `65`): rejected.
  - `test_time_signature_format` (parametrize `"4-4"`, `"four"`, `""`): rejected; `"7/8"` accepted.
  - `test_instrument_stripped_and_unique`: `" BD "` stores as `"BD"`; rows `"BD"` and `" BD"` in one grid rejected with a message containing `"BD"`.
  - `test_empty_rows_hits_name_grids_rejected`: `rows=[]`, `hits=[]`, `name="  "`, `instrument=""`, `grids=[]` each rejected.
  - `test_lowest_grid_confidence`: grids `high`, `low`, `medium` → `"low"`.
- [ ] **Step 2: Run** `uv run pytest tests/test_drum_grid.py -v`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** the models in `src/mnemo/figures/drum_grid.py` with `Field` constraints for lengths/bounds, a field validator for strip/sort/dedupe, and a `DrumGrid` model validator for hit range and duplicate instruments. Import `Confidence` from `mnemo.models`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat: drum-grid transcription schema`.

### Task 2: Save, render and carry `drum_grid`

**Files:**
- Modify: `src/mnemo/models.py` (`FigureKind`, `SavableKind`)
- Modify: `src/mnemo/figures/text.py` (`render_text`, new `content_type_for`)
- Modify: `src/mnemo/services/figure_service.py` (`_validated`, `save_transcription`)
- Modify: `src/mnemo/figures/carry.py` (carry-over content type)
- Test: `tests/test_figure_transcription.py` or `tests/test_figure_service.py` (render), `tests/test_figure_service.py` (save), `tests/test_figures_ingest.py` (reindex)

**Interfaces:**
- Consumes: Task 1's `DrumGridTranscription`, `lowest_grid_confidence`.
- Produces: `FigureKind`/`SavableKind` include `"drum_grid"`; `content_type_for(kind: str) -> ContentType` (NOTATION for `notation` and `drum_grid`, else FIGURE); `render_text(label, kind, description, transcription: Transcription | DrumGridTranscription | None, confidence, caption="") -> str`.

- [ ] **Step 1: Write the failing tests:**
  - `test_render_drum_grid`: the spec's Bossa 4 grid with label `"Image 5"`, `description=""`, confidence `high` renders exactly:
    ```
    Image 5 [drum grid; confidence high]
    Bossa: 4 (Bossa Nova, 4/4, 16 steps)
      CY: 1 3 5 7 9 11 13 15
      CH: 5 13
      RS: 4 7 11 12 15
      BD: 1 7 9 15
    ```
  - `test_render_drum_grid_details`: no style → heading `Bossa: 4 (4/4, 16 steps)`; `unsure=["BD 9", "SD 3"]` → heading ends ` (unsure: BD 9, SD 3)`; a non-empty description renders as `[drum grid, <description>; confidence high]`; a caption is the line after the heading (as notation does); two grids render as two blocks in order.
  - `test_content_type_for`: `notation`, `drum_grid` → `NOTATION`; `diagram`, `photo`, `other`, `unknown` → `FIGURE`.
  - `test_save_drum_grid` (service, temp DB, existing figure fixture): save `kind="drum_grid"` with two grids of confidence `high` and `medium`, no confidence passed → returns success; the figure row has kind `drum_grid`, confidence `medium`, transcription equal to the model_dump (hits sorted); the chunk's content_type is `notation` and its content starts with the rendered text and ends with the fixture's `In the text:` line; a notation-filtered keyword search for `"Bossa"` finds it.
  - `test_save_drum_grid_without_description_ok` and `test_save_drum_grid_requires_transcription`: `transcription=None` → `FigureError` mentioning `drum_grid`.
  - `test_save_drum_grid_with_notation_body_rejected`: body `{"staves": [...], "events": [...]}` → `FigureError` whose message contains `grids`.
  - `test_resave_drum_grid_as_diagram_resets_content_type`: content_type back to `figure`.
  - `test_reindex_keeps_drum_grid_notation` (ingest tests): save a drum grid, reindex the same book; the carried chunk's content_type is `notation` and its content is the saved rendered text plus the context line.
- [ ] **Step 2: Run** `uv run pytest tests/test_figure_service.py tests/test_figures_ingest.py tests/test_figure_transcription.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** Add `"drum_grid"` to both Literals. In `_validated`, a `drum_grid` branch mirroring notation's (requires a transcription, validates `DrumGridTranscription`, same structured error, confidence defaults to `lowest_grid_confidence`); the `_validated` return type widens accordingly. `render_text` dispatches on kind. Replace both `ContentType.NOTATION if kind == "notation" else ContentType.FIGURE` sites (`figure_service.save_transcription`, `carry.py`) with `content_type_for`.
- [ ] **Step 4: Run** the Step 2 command, then the full gates. Expected: PASS, all gates clean.
- [ ] **Step 5: Commit** `feat: save drum grids as notation figures`.

### Task 3: `get_figure` returns the saved JSON; tool docs

**Files:**
- Modify: `src/mnemo/mcp/tools_figures.py` (`_header`, docstrings of `list_figures`, `get_figure`, `save_figure_transcription`)
- Test: `tests/test_mcp_figures.py`

**Interfaces:**
- Consumes: Task 2's kind and save path.

- [ ] **Step 1: Write the failing tests:**
  - `test_get_figure_header_has_json_for_drum_grid`: after a `drum_grid` save, the header contains `Saved data (JSON):` followed by a line that `json.loads` to the stored transcription.
  - `test_get_figure_header_has_json_for_notation`: same for a notation save.
  - `test_get_figure_header_no_json_for_diagram`: a diagram save has no `Saved data (JSON):`.
  - `test_get_figure_header_never_shows_context` (existing check still passes with the JSON present).
  - `test_list_figures_filters_drum_grid`: two figures, one saved as `drum_grid`; `kind="drum_grid"` lists only it and the summary line contains `1 drum_grid`.
- [ ] **Step 2: Run** `uv run pytest tests/test_mcp_figures.py -v`. Expected: new tests FAIL.
- [ ] **Step 3: Implement.** In `_header`, when `f.rendered` and `f.transcription is not None`, add `""`, `"Saved data (JSON):"`, and `json.dumps(f.transcription, ensure_ascii=False)` on one line after the rendered text. Docstrings name `drum_grid` among the kinds and describe its transcription as `{"grids": [...]}` with the field list from Global Constraints.
- [ ] **Step 4: Run** the Step 2 command and the full gates. Expected: PASS, clean.
- [ ] **Step 5: Commit** `feat: get_figure returns saved transcription data`.

### Task 4: Skill, docs and version

**Files:**
- Modify: `plugin/skills/transcribe-figures/SKILL.md`
- Modify: `README.md` (Figures section)
- Modify: `pyproject.toml`, `plugin/.claude-plugin/plugin.json`, `CLAUDE.md` ("Current version"), `uv.lock`

- [ ] **Step 1: Skill.** Bump to `transcribe-figures/2`. Add `drum_grid` to the classification step. Add a "Drum grids" section with the spec's five rules, verbatim in substance, and a compact JSON example (one grid, two rows). Keep it under ~25 lines.
- [ ] **Step 2: README.** One short paragraph: drum/step-sequencer grids save as `drum_grid`, are searchable as notation, and `get_figure` returns their JSON.
- [ ] **Step 3: Version.** 5.8.0 in all three places; run `uv lock`.
- [ ] **Step 4: Run** the full gates. Expected: clean, including the plugin/pyproject version test.
- [ ] **Step 5: Commit** `docs: drum grids in the transcribe-figures skill; 5.8.0`.

### Acceptance (controller, after the final review)

On a copy of the library (HOME redirected; never `~/.mnemo`), reindex *260 Drum Machine Patterns* (`020e51`), have a blind reader transcribe the three test pages (`img0035.jpg`, `img0063.jpg`, `img0098.jpg`) through the real tool impls, and score the saved grids against the pixel key at `/private/tmp/claude-502/s/624565108377/scratchpad/drum_answer_key.txt` (171 hits; row order AC CY CH OH HT MT SD RS LT CPS CB BD). Delete the copy afterwards.
