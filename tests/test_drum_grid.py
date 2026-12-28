"""Tests for the drum-grid transcription schema."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from mnemo.figures.drum_grid import DrumGridTranscription, lowest_grid_confidence


def grid(**overrides: Any) -> dict[str, Any]:
    g: dict[str, Any] = {
        "name": "Bossa: 4",
        "style": "Bossa Nova",
        "time_signature": "4/4",
        "steps": 16,
        "rows": [
            {"instrument": "CY", "hits": [1, 3, 5, 7, 9, 11, 13, 15]},
            {"instrument": "CH", "hits": [5, 13]},
            {"instrument": "RS", "hits": [4, 7, 11, 12, 15]},
            {"instrument": "BD", "hits": [1, 7, 9, 15]},
        ],
        "confidence": "high",
        "unsure": [],
    }
    g.update(overrides)
    return g


def parse(*grids: dict[str, Any]) -> DrumGridTranscription:
    return DrumGridTranscription.model_validate({"grids": list(grids)})


def test_valid_grid_parses() -> None:
    t = parse(grid())
    assert t.grids[0].rows[3].hits == [1, 7, 9, 15]
    assert t.grids[0].style == "Bossa Nova"


def test_hits_sorted_and_deduplicated() -> None:
    t = parse(grid(rows=[{"instrument": "BD", "hits": [9, 1, 9, "5"]}]))
    assert t.grids[0].rows[0].hits == [1, 5, 9]


@pytest.mark.parametrize("hit", [0, 17, -1])
def test_hit_out_of_range_rejected(hit: int) -> None:
    with pytest.raises(ValidationError, match="step"):
        parse(grid(rows=[{"instrument": "BD", "hits": [1, hit]}]))


@pytest.mark.parametrize("steps", [0, 65])
def test_steps_bounds(steps: int) -> None:
    with pytest.raises(ValidationError):
        parse(grid(steps=steps, rows=[{"instrument": "BD", "hits": [1]}]))


@pytest.mark.parametrize("sig", ["4-4", "four", ""])
def test_time_signature_format(sig: str) -> None:
    with pytest.raises(ValidationError):
        parse(grid(time_signature=sig))
    assert parse(grid(time_signature="7/8")).grids[0].time_signature == "7/8"


def test_instrument_stripped_and_unique() -> None:
    t = parse(grid(rows=[{"instrument": " BD ", "hits": [1]}]))
    assert t.grids[0].rows[0].instrument == "BD"
    rows = [{"instrument": "BD", "hits": [1]}, {"instrument": " BD", "hits": [5]}]
    with pytest.raises(ValidationError, match="BD"):
        parse(grid(rows=rows))


@pytest.mark.parametrize(
    "body",
    [
        {"grids": [grid(rows=[])]},
        {"grids": [grid(rows=[{"instrument": "BD", "hits": []}])]},
        {"grids": [grid(name="  ")]},
        {"grids": [grid(rows=[{"instrument": "", "hits": [1]}])]},
        {"grids": []},
    ],
)
def test_empty_rows_hits_name_grids_rejected(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        DrumGridTranscription.model_validate(body)


def test_lowest_grid_confidence() -> None:
    t = parse(grid(confidence="high"), grid(confidence="low"), grid(confidence="medium"))
    assert lowest_grid_confidence(t) == "low"


@pytest.mark.parametrize(
    "body",
    [
        {"grids": [grid(unsur=["BD 9"])]},
        {"grids": [grid(rows=[{"instrument": "BD", "hits": [1], "accent": True}])]},
        {"grids": [grid()], "legend": {}},
    ],
)
def test_unknown_keys_rejected(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="Extra inputs"):
        DrumGridTranscription.model_validate(body)


def test_time_signature_optional() -> None:
    body = {k: v for k, v in grid().items() if k != "time_signature"}
    assert parse(body).grids[0].time_signature is None


def test_flams_sorted_and_deduplicated() -> None:
    t = parse(grid(rows=[{"instrument": "SD", "hits": [5, 9, 13], "flams": [13, 5, 13]}]))
    assert t.grids[0].rows[0].flams == [5, 13]


def test_flams_default_to_none() -> None:
    assert parse(grid()).grids[0].rows[0].flams == []


def test_flam_off_a_hit_rejected() -> None:
    with pytest.raises(ValidationError, match="SD: flam at step 6 is not a hit"):
        parse(grid(rows=[{"instrument": "SD", "hits": [5, 13], "flams": [5, 6]}]))
