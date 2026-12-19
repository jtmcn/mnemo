"""Text written into a figure's chunk."""

from __future__ import annotations

from mnemo.figures.transcription import FigureEvent, Transcription
from mnemo.models import Confidence, FigureKind


def placeholder_text(label: str, caption: str) -> str:
    """The chunk text of a figure nobody has transcribed yet."""
    text = f"{label} [figure, not yet transcribed]"
    return f"{text} {caption}" if caption else text


def chunk_text(text: str, context: str) -> str:
    """A figure's chunk: its own text, then the book's sentences that cite it."""
    return f"{text}\nIn the text: {context}" if context else text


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
    transcription: Transcription | None,
    confidence: Confidence,
    caption: str = "",
) -> str:
    """The chunk text of a transcribed figure, with its printed caption."""
    if kind != "notation" or transcription is None:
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
