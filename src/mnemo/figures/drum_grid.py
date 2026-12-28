"""Schema of a saved drum grid: instruments by step, as a drum machine shows them."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from mnemo.models import Confidence

_RANK: dict[str, int] = {"low": 0, "medium": 1, "high": 2}


# Agents write this JSON; a misspelled key must fail, not vanish.
class GridRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instrument: str
    hits: list[int] = Field(min_length=1)
    # The hits printed with a flam mark.
    flams: list[int] = []

    @field_validator("instrument")
    @classmethod
    def _instrument(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("instrument must not be empty")
        return v

    @field_validator("hits", "flams")
    @classmethod
    def _steps(cls, v: list[int]) -> list[int]:
        return sorted(set(v))

    @model_validator(mode="after")
    def _flams_are_hits(self) -> GridRow:
        for step in self.flams:
            if step not in self.hits:
                raise ValueError(f"{self.instrument}: flam at step {step} is not a hit")
        return self


class DrumGrid(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    style: str | None = None
    # Optional: many grids print none, and a reader must not invent one.
    time_signature: str | None = Field(default=None, pattern=r"^\d+/\d+$")
    steps: int = Field(ge=1, le=64)
    rows: list[GridRow] = Field(min_length=1)
    confidence: Confidence
    unsure: list[str] = []

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("name must not be empty")
        return v

    @model_validator(mode="after")
    def _validate(self) -> DrumGrid:
        seen: set[str] = set()
        for row in self.rows:
            if row.instrument in seen:
                raise ValueError(f"instrument {row.instrument!r} appears twice")
            seen.add(row.instrument)
            bad = [h for h in row.hits if not 1 <= h <= self.steps]
            if bad:
                raise ValueError(f"{row.instrument}: step {bad[0]} is outside 1..{self.steps}")
        return self


class DrumGridTranscription(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grids: list[DrumGrid] = Field(min_length=1)


def lowest_grid_confidence(t: DrumGridTranscription) -> Confidence:
    """The weakest confidence among the grids."""
    lowest: Confidence = "high"
    for g in t.grids:
        if _RANK[g.confidence] < _RANK[lowest]:
            lowest = g.confidence
    return lowest
