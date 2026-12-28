"""Text written into a figure's chunk."""

from __future__ import annotations

from mnemo.figures.drum_grid import DrumGrid, DrumGridTranscription, GridRow
from mnemo.figures.transcription import FigureEvent, Transcription
from mnemo.models import Confidence, ContentType, FigureKind


def placeholder_text(label: str, caption: str) -> str:
    """The chunk text of a figure nobody has transcribed yet."""
    text = f"{label} [figure, not yet transcribed]"
    return f"{text} {caption}" if caption else text


def chunk_text(text: str, context: str) -> str:
    """A figure's chunk: its own text, then the book's sentences that cite it."""
    return f"{text}\nIn the text: {context}" if context else text


def content_type_for(kind: str) -> ContentType:
    """The chunk content type of a figure saved as kind."""
    return ContentType.NOTATION if kind in ("notation", "drum_grid") else ContentType.FIGURE


def _row_line(row: GridRow) -> str:
    line = f"  {row.instrument}: {' '.join(map(str, row.hits))}"
    return f"{line} (flam: {' '.join(map(str, row.flams))})" if row.flams else line


def _grid_lines(grid: DrumGrid) -> list[str]:
    details = ", ".join(x for x in (grid.style, grid.time_signature, f"{grid.steps} steps") if x)
    heading = f"{grid.name} ({details})"
    if grid.unsure:
        heading += f" (unsure: {', '.join(grid.unsure)})"
    return [heading, *(_row_line(r) for r in grid.rows)]


def _event_line(event: FigureEvent) -> str:
    parts = [f"{event.symbol or f'bar {event.bar}'}:"]
    parts += event.chord_notes
    if event.degrees:
        parts.append(f"({' '.join(event.degrees)}, {event.degrees_source})")
    if event.melody:
        parts += ["melody", *event.melody]
    if event.confidence == "low":
        parts.append(f"(uncertain: {event.unreadable})" if event.unreadable else "(uncertain)")
    return " ".join(parts)


def render_text(
    label: str,
    kind: FigureKind,
    description: str,
    transcription: Transcription | DrumGridTranscription | None,
    confidence: Confidence,
    caption: str = "",
) -> str:
    """The chunk text of a transcribed figure, with its printed caption."""
    if kind == "drum_grid" and isinstance(transcription, DrumGridTranscription):
        about = f", {description.strip()}" if description.strip() else ""
        lines = [f"{label} [drum grid{about}; confidence {confidence}]"]
        if caption:
            lines.append(caption)
        for grid in transcription.grids:
            lines += _grid_lines(grid)
        return "\n".join(lines)
    if kind != "notation" or not isinstance(transcription, Transcription):
        text = f"{label} [{kind}] {description}"
        return f"{text} {caption}" if caption else text
    clefs = "/".join(dict.fromkeys(s.clef for s in transcription.staves))
    key = f", {description.strip()}" if description.strip() else ""
    lines = [f"{label} [notation: {clefs} clef{key}; confidence {confidence}]"]
    if caption:
        lines.append(caption)
    lines += [_event_line(e) for e in transcription.events]
    labels = [x for e in transcription.events for x in e.labels]
    if labels:
        lines.append(f"Labels: {'; '.join(labels)}")
    return "\n".join(lines)
