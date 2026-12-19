"""The book's own sentences that cite a figure, added to its chunk."""

from __future__ import annotations

from mnemo.figures.context import CONTEXT_CAP, figure_contexts
from mnemo.figures.text import chunk_text
from mnemo.models import ContentType
from mnemo.parsing.models import ContentBlock, FigureImage


def text(content: str) -> ContentBlock:
    return ContentBlock(content=content, content_type=ContentType.TEXT, section_path=["Ch 7"])


def fig(label: str, href: str = "g/a.png") -> ContentBlock:
    image = FigureImage(href, b"x", "image/png", 100, 100, label, "")
    return ContentBlock(
        content=f"{label} [figure, not yet transcribed]",
        content_type=ContentType.FIGURE,
        section_path=["Ch 7"],
        figure=image,
    )


def test_collects_sentences_citing_the_figure_number() -> None:
    blocks = [
        text("Intro. Play the voicing in Figure 7-2 slowly. Then rest!"),
        fig("Figure 7-2"),
        text("See fig. 7-2 again? Also FIG 7-2 here. Figure 7-20 is different."),
        text("Figures 7-25 and figure 7-25 are not it. Nor is figure 7-2-1. Or figure 7-2a."),
        text("FIG. 7-2 stays whole."),
    ]
    assert figure_contexts(blocks) == {
        "Figure 7-2": "Play the voicing in Figure 7-2 slowly. See fig. 7-2 again? "
        "Also FIG 7-2 here. FIG. 7-2 stays whole."
    }


def test_sentences_are_deduplicated_and_shared_by_a_label() -> None:
    blocks = [
        text("Figure 3-7 shows two tunes."),
        fig("Figure 3-7", "g/a.png"),
        fig("Figure 3-7", "g/b.png"),
        text("Figure 3-7 shows two tunes."),
    ]
    assert figure_contexts(blocks) == {"Figure 3-7": "Figure 3-7 shows two tunes."}


def test_only_numbered_figure_labels_get_context() -> None:
    blocks = [
        text("Image 1 is a photo. Bill Evans plays here. Example 4 swings."),
        fig("Image 1"),
        fig("Bill Evans", "g/b.png"),
        fig("Example 4", "g/c.png"),
        fig("Figure 9", "g/d.png"),
    ]
    assert figure_contexts(blocks) == {}


def test_only_text_blocks_are_read() -> None:
    code = ContentBlock(
        content="# Figure 1-1 is here.", content_type=ContentType.CODE, section_path=["Ch 1"]
    )
    assert figure_contexts([code, fig("Figure 1-1")]) == {}


def test_context_is_capped_on_a_sentence_boundary() -> None:
    sentence = "Figure 1-1 " + "x" * 280 + "."
    blocks = [text(f"{sentence} {sentence.replace('x', 'y')} {sentence.replace('x', 'z')}")]
    context = figure_contexts([*blocks, fig("Figure 1-1")])["Figure 1-1"]
    assert context == f"{sentence} {sentence.replace('x', 'y')}"
    assert len(context) <= CONTEXT_CAP


def test_a_single_long_sentence_is_cut_at_the_cap() -> None:
    long = "Figure 1-1 " + "x" * 900 + "."
    context = figure_contexts([text(long), fig("Figure 1-1")])["Figure 1-1"]
    assert context == long[:CONTEXT_CAP]


def test_chunk_text_adds_the_context_line_only_when_present() -> None:
    assert chunk_text("Figure 1-1 [photo] A piano.", "") == "Figure 1-1 [photo] A piano."
    assert (
        chunk_text("Figure 1-1 [photo] A piano.", "Figure 1-1 shows it.")
        == "Figure 1-1 [photo] A piano.\nIn the text: Figure 1-1 shows it."
    )
