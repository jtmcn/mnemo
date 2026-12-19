import pytest
from pydantic import ValidationError

from mnemo.figures.drum_grid import DrumGridTranscription
from mnemo.figures.text import content_type_for, render_text
from mnemo.figures.transcription import (
    FigureEvent,
    Staff,
    Transcription,
    lowest_confidence,
)
from mnemo.models import ContentType


def _t(*events: FigureEvent) -> Transcription:
    return Transcription(staves=[Staff(clef="bass", key_signature="none")], events=list(events))


def test_render_notation_matches_spec_example():
    t = _t(
        FigureEvent(
            bar=1,
            symbol="D-7",
            chord_notes=["F3", "A3", "C4", "E4"],
            degrees=["3", "5", "7", "9"],
            degrees_source="printed",
            confidence="high",
        ),
        FigureEvent(
            bar=1,
            symbol="G7",
            chord_notes=["F3", "A3", "B3", "E4"],
            degrees=["7", "9", "3", "13"],
            degrees_source="printed",
            confidence="high",
        ),
        FigureEvent(
            bar=2,
            symbol="CΔ",
            chord_notes=["E3", "G3", "A3", "D4"],
            degrees=["3", "5", "6", "9"],
            degrees_source="printed",
            confidence="high",
            labels=["little finger: 3rd"],
        ),
    )
    text = render_text("Figure 7-2", "notation", "C major", t, lowest_confidence(t))
    lines = text.splitlines()
    assert lines[0] == "Figure 7-2 [notation: bass clef, C major; confidence high]"
    assert "D-7: F3 A3 C4 E4 (3 5 7 9, printed)" in text
    assert "G7: F3 A3 B3 E4 (7 9 3 13, printed)" in text
    assert lines[-1] == "Labels: little finger: 3rd"


def test_low_event_says_uncertain():
    t = _t(
        FigureEvent(
            bar=1,
            symbol="C",
            chord_notes=["C4"],
            confidence="low",
            unreadable="second chord stack unclear",
        )
    )
    line = render_text("Figure 1", "notation", "C major", t, "low").splitlines()[1]
    assert line.endswith("(uncertain: second chord stack unclear)")


def test_melody_follows_chord():
    t = _t(
        FigureEvent(
            bar=1,
            symbol="G7",
            chord_notes=["F4", "B4"],
            melody=["B4"],
            confidence="high",
        )
    )
    assert "G7: F4 B4 melody B4" in render_text("F", "notation", "C major", t, "high")


def test_event_without_symbol_uses_bar():
    t = _t(FigureEvent(bar=3, melody=["A5", "G5"], confidence="high"))
    assert "bar 3: melody A5 G5" in render_text("F", "notation", "G major", t, "high")


@pytest.mark.parametrize("description", ["", "  "])
def test_notation_header_without_description(description):
    t = _t(FigureEvent(bar=1, chord_notes=["C3"], confidence="high"))
    header = render_text("Figure 7-2", "notation", description, t, "high").splitlines()[0]
    assert header == "Figure 7-2 [notation: bass clef; confidence high]"


def test_diagram_and_photo_render_one_line():
    assert (
        render_text("Figure 3-3", "diagram", "Cycle of fifths: C F Bb", None, "high")
        == "Figure 3-3 [diagram] Cycle of fifths: C F Bb"
    )
    assert render_text("Image 1", "photo", "A piano.", None, "high") == ("Image 1 [photo] A piano.")


@pytest.mark.parametrize("bad", ["H4", "C", "Cb#4", "c4", "C44", "C4\n", "C\u0664"])
def test_bad_note_rejected(bad):
    with pytest.raises(ValidationError):
        FigureEvent(bar=1, chord_notes=[bad], confidence="high")
    with pytest.raises(ValidationError):
        FigureEvent(bar=1, melody=[bad], confidence="high")


@pytest.mark.parametrize("good", ["C4", "F#3", "Bb2", "G##5", "Dbb4", "C-1"])
def test_good_note_accepted(good):
    FigureEvent(bar=1, chord_notes=[good], confidence="high")


def test_degrees_need_source():
    with pytest.raises(ValidationError):
        FigureEvent(bar=1, degrees=["3"], confidence="high")


def test_transcription_needs_events_and_staves():
    with pytest.raises(ValidationError):
        Transcription(staves=[Staff(clef="bass", key_signature="none")], events=[])
    with pytest.raises(ValidationError):
        Transcription(staves=[], events=[FigureEvent(bar=1, confidence="high")])


def test_lowest_confidence():
    def ev(c):
        return FigureEvent(bar=1, confidence=c)

    assert lowest_confidence(_t(ev("high"), ev("medium"))) == "medium"
    assert lowest_confidence(_t(ev("medium"), ev("low"), ev("high"))) == "low"
    assert lowest_confidence(_t(ev("high"))) == "high"


GRID = {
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
}


def _grids(*grids: dict) -> DrumGridTranscription:
    return DrumGridTranscription.model_validate({"grids": list(grids)})


def test_render_drum_grid():
    text = render_text("Image 5", "drum_grid", "", _grids(GRID), "high")
    assert text == (
        "Image 5 [drum grid; confidence high]\n"
        "Bossa: 4 (Bossa Nova, 4/4, 16 steps)\n"
        "  CY: 1 3 5 7 9 11 13 15\n"
        "  CH: 5 13\n"
        "  RS: 4 7 11 12 15\n"
        "  BD: 1 7 9 15"
    )


def test_render_drum_grid_details():
    plain = {**GRID, "style": None, "unsure": ["BD 9", "SD 3"]}
    second = {**GRID, "name": "Bossa: 5"}
    lines = render_text(
        "Image 5",
        "drum_grid",
        "Afro-Cuban",
        _grids(plain, second),
        "high",
        caption="Two bossa patterns",
    ).splitlines()
    assert lines[0] == "Image 5 [drum grid, Afro-Cuban; confidence high]"
    assert lines[1] == "Two bossa patterns"
    assert lines[2] == "Bossa: 4 (4/4, 16 steps) (unsure: BD 9, SD 3)"
    assert lines[7] == "Bossa: 5 (Bossa Nova, 4/4, 16 steps)"


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("notation", ContentType.NOTATION),
        ("drum_grid", ContentType.NOTATION),
        ("diagram", ContentType.FIGURE),
        ("photo", ContentType.FIGURE),
        ("other", ContentType.FIGURE),
        ("unknown", ContentType.FIGURE),
    ],
)
def test_content_type_for(kind, expected):
    assert content_type_for(kind) == expected


def test_render_drum_grid_without_time_signature():
    g = {k: v for k, v in GRID.items() if k != "time_signature"}
    text = render_text("Image 5", "drum_grid", "", _grids(g), "high")
    assert text.splitlines()[1] == "Bossa: 4 (Bossa Nova, 16 steps)"
