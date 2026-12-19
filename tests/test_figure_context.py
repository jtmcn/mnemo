"""The book's own sentences that cite a figure, added to its chunk."""

from __future__ import annotations

import time

import pytest

from mnemo.figures.context import CONTEXT_CAP, figure_contexts
from mnemo.figures.text import chunk_text
from mnemo.models import ContentType
from mnemo.parsing.models import ContentBlock, FigureImage


def text(content: str, section: str = "Ch 7") -> ContentBlock:
    return ContentBlock(content=content, content_type=ContentType.TEXT, section_path=[section])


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
        "g/a.png": "Play the voicing in Figure 7-2 slowly. See fig. 7-2 again? "
        "Also FIG 7-2 here. FIG. 7-2 stays whole."
    }


def test_sentences_are_deduplicated_and_shared_by_a_label() -> None:
    blocks = [
        text("Figure 3-7 shows two tunes."),
        fig("Figure 3-7", "g/a.png"),
        fig("Figure 3-7", "g/b.png"),
        text("Figure 3-7 shows two tunes."),
    ]
    shared = "Figure 3-7 shows two tunes."
    assert figure_contexts(blocks) == {"g/a.png": shared, "g/b.png": shared}


def test_only_numbered_figure_labels_get_citing_sentences() -> None:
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
    context = figure_contexts([*blocks, fig("Figure 1-1")])["g/a.png"]
    assert context == f"{sentence} {sentence.replace('x', 'y')}"
    assert len(context) <= CONTEXT_CAP


def test_the_sentence_after_any_figure_is_added() -> None:
    blocks = [
        text("Intro."),
        fig("Image 1"),
        text("The left hand plays a rootless voicing. More."),
        fig("Bill Evans", "g/b.png"),
        text("He liked it. Yes."),
    ]
    assert figure_contexts(blocks) == {
        "g/a.png": "The left hand plays a rootless voicing.",
        "g/b.png": "He liked it.",
    }


def test_citing_sentences_come_before_the_following_one() -> None:
    blocks = [
        text("Look at Figure 7-3 now."),
        fig("Figure 7-3"),
        text("Some pianists call these the A position. Next."),
    ]
    assert figure_contexts(blocks) == {
        "g/a.png": "Look at Figure 7-3 now. Some pianists call these the A position."
    }


def test_the_following_sentence_is_not_repeated_when_it_cites() -> None:
    blocks = [fig("Figure 7-3"), text("Figure 7-3 is rootless. Next.")]
    assert figure_contexts(blocks) == {"g/a.png": "Figure 7-3 is rootless."}


def test_the_following_sentence_stays_within_the_section() -> None:
    assert figure_contexts([fig("Image 1"), text("A new chapter.", section="Ch 8")]) == {}


def test_a_run_of_images_shares_the_sentence_after_its_last() -> None:
    blocks = [fig("Figure 3-7", "g/a.png"), fig("Figure 3-7", "g/b.png"), text("Two tunes. X.")]
    assert figure_contexts(blocks) == {"g/a.png": "Two tunes.", "g/b.png": "Two tunes."}


def test_a_figure_followed_by_another_figure_gets_no_following_sentence() -> None:
    blocks = [fig("Figure 7-14", "g/a.png"), fig("Bill Evans", "g/b.png"), text("A photo. X.")]
    assert figure_contexts(blocks) == {"g/b.png": "A photo."}


def test_the_following_sentence_is_looked_for_in_the_next_two_blocks() -> None:
    code = ContentBlock(content="x = 1", content_type=ContentType.CODE, section_path=["Ch 7"])
    assert figure_contexts([fig("Image 1"), code, text("Then this. X.")]) == {
        "g/a.png": "Then this."
    }
    assert figure_contexts([fig("Image 1"), code, code, text("Too far. X.")]) == {}


def test_a_repeated_image_takes_its_first_occurrence() -> None:
    blocks = [fig("Figure 1-1"), text("First. X."), fig("Figure 1-9"), text("Second. X.")]
    assert figure_contexts(blocks) == {"g/a.png": "First."}


def test_chunk_text_adds_the_context_line_only_when_present() -> None:
    assert chunk_text("Figure 1-1 [photo] A piano.", "") == "Figure 1-1 [photo] A piano."
    assert (
        chunk_text("Figure 1-1 [photo] A piano.", "Figure 1-1 shows it.")
        == "Figure 1-1 [photo] A piano.\nIn the text: Figure 1-1 shows it."
    )


def test_sentences_ending_in_a_closing_quote_are_split() -> None:
    blocks = [
        fig("Figure 4-8"),
        text("Play “E-7 and A7.” Then rest. “Figure 4-8 is a II-V.” Next."),
    ]
    assert figure_contexts(blocks) == {"g/a.png": "“Figure 4-8 is a II-V.” Play “E-7 and A7.”"}


def test_a_hard_cut_ends_on_a_word_boundary() -> None:
    long = "Figure 1-1 " + "words " * 200 + "end."
    assert long[CONTEXT_CAP - 1] != " " and long[CONTEXT_CAP] != " "  # a plain cut splits a word
    context = figure_contexts([text(long), fig("Figure 1-1")])["g/a.png"]
    assert len(context) <= CONTEXT_CAP and long.startswith(context)
    assert context.split()[-1] == "words"


def test_abbreviations_and_initials_do_not_end_a_sentence() -> None:
    blocks = [
        fig("Image 1"),
        text("Mr. K. Evans played it, e.g. in No. 3 with Dr. Lee. The end. X."),
    ]
    assert figure_contexts(blocks) == {
        "g/a.png": "Mr. K. Evans played it, e.g. in No. 3 with Dr. Lee."
    }


def test_a_lowercase_word_after_a_period_does_not_start_a_sentence() -> None:
    assert figure_contexts([fig("Image 1"), text("Use a 7. chord here. X.")]) == {
        "g/a.png": "Use a 7. chord here."
    }


@pytest.mark.parametrize(
    "credit",
    [
        "All Rights Reserved.",
        "Photo © by Phil Bray",
        "Photo © Lebrecht The tritone is unstable.",
        "Photo © by Mary Lou Williams The tritone resolves.",
        "Phil Stern Photo ©1958 Note: To use this book, read music.",
        "© 1959 Fantasy Records.",
        "Copyright 1931 Metro-Goldwyn-Mayer, Inc.",
    ],
)
def test_a_sentence_starting_with_or_made_of_a_credit_is_left_out(credit: str) -> None:
    assert figure_contexts([fig("Image 1"), text(credit)]) == {}


@pytest.mark.parametrize(
    "prose",
    [
        "Courtesy of the band, he played figure 3-1 softly.",
        "Copyright law limits figure 3-1 to four bars.",
        "Photographs of figure 3-1 are rare.",
    ],
)
def test_prose_that_opens_like_a_credit_is_kept(prose: str) -> None:
    assert figure_contexts([text(prose), fig("Figure 3-1")]) == {"g/a.png": prose}


def test_the_following_sentence_still_fits_after_citing_ones_overflow() -> None:
    cite = "Figure 1-1 " + "x" * 280 + "."
    blocks = [
        text(f"{cite} {cite.replace('x', 'y')} {cite.replace('x', 'z')}"),
        fig("Figure 1-1"),
        text("Short one. X."),
    ]
    context = figure_contexts(blocks)["g/a.png"]
    assert context == f"{cite} {cite.replace('x', 'y')} Short one."


def test_contexts_scale_to_a_large_book() -> None:
    blocks: list[ContentBlock] = []
    for i in range(2000):
        prose = " ".join(f"See figure {i}-{j} for line {j}." for j in range(20))
        blocks += [text(prose), fig(f"Figure {i}-1", f"g/{i}.png")]
    start = time.perf_counter()
    contexts = figure_contexts(blocks)
    assert time.perf_counter() - start < 3.0
    assert contexts["g/7.png"] == "See figure 7-1 for line 1. See figure 8-0 for line 0."


def test_a_key_name_after_a_lowercase_word_ends_a_sentence() -> None:
    blocks = [
        text("Look at figure 7-2, a II-V-I in the key of C. Play the D-7 chord."),
        fig("Figure 7-2"),
    ]
    assert figure_contexts(blocks) == {"g/a.png": "Look at figure 7-2, a II-V-I in the key of C."}
