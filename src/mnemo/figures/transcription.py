"""Schema of a saved music transcription."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from mnemo.models import Confidence

NOTE_RE = re.compile(r"^[A-G](#|##|b|bb)?-?[0-9]\Z")
_RANK: dict[str, int] = {"low": 0, "medium": 1, "high": 2}


def _check_notes(notes: list[str]) -> list[str]:
    for note in notes:
        if not NOTE_RE.fullmatch(note):
            raise ValueError(f"not a note name: {note!r}")
    return notes


class Staff(BaseModel):
    clef: Literal["treble", "bass", "alto", "tenor", "percussion"]
    key_signature: str
    time_signature: str | None = None


class FigureEvent(BaseModel):
    bar: int
    ending: int | None = None
    symbol: str | None = None
    melody: list[str] = []
    chord_notes: list[str] = []
    degrees: list[str] | None = None
    degrees_source: Literal["printed", "derived"] | None = None
    labels: list[str] = []
    confidence: Confidence
    unreadable: str | None = None

    @model_validator(mode="after")
    def _validate(self) -> FigureEvent:
        _check_notes(self.melody)
        _check_notes(self.chord_notes)
        if self.degrees is not None and self.degrees_source is None:
            raise ValueError("degrees_source is required when degrees is set")
        return self


class Transcription(BaseModel):
    staves: list[Staff] = Field(min_length=1)
    events: list[FigureEvent] = Field(min_length=1)


def lowest_confidence(t: Transcription) -> Confidence:
    """The weakest confidence among the events."""
    lowest: Confidence = "high"
    for event in t.events:
        if _RANK[event.confidence] < _RANK[lowest]:
            lowest = event.confidence
    return lowest
