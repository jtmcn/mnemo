"""Tests for figure extraction from EPUB images."""

from __future__ import annotations

import logging
from io import BytesIO
from pathlib import Path

import pytest
from ebooklib import epub
from PIL import Image

from mnemo.epub import EPUBParser
from mnemo.figures.text import placeholder_text
from mnemo.models import ContentType
from mnemo.parsing.models import ContentBlock
from tests.fixtures.epub_factory import create_test_epub


def png(width: int, height: int) -> bytes:
    out = BytesIO()
    Image.new("L", (width, height), 255).save(out, format="PNG")
    return out.getvalue()


def blocks_of(
    tmp_path: Path,
    content: str,
    images: dict[str, bytes] | None = None,
    cover: bytes | None = None,
) -> list[ContentBlock]:
    path = create_test_epub(
        chapters=[{"title": "Chapter 3", "content": content}],
        output_path=tmp_path / "book.epub",
        images=images,
        cover=cover,
    )
    _, blocks = EPUBParser().parse(path)
    return blocks


def figures(blocks: list[ContentBlock]) -> list[ContentBlock]:
    return [b for b in blocks if b.content_type == ContentType.FIGURE]


def test_placeholder_text_appends_caption_when_present() -> None:
    assert placeholder_text("Figure 7-2", "") == "Figure 7-2 [figure, not yet transcribed]"
    assert (
        placeholder_text("Figure 7-2", "Shell voicings")
        == "Figure 7-2 [figure, not yet transcribed] Shell voicings"
    )


def test_marker_paragraph_labels_the_figure_and_leaves_the_prose(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p>Play it.</p><p class="figure"><strong>Figure 3-2</strong></p>'
        '<p class="image"><img src="graphics/a.png"/></p><p>Now think.</p>',
        images={"graphics/a.png": png(200, 120)},
    )
    kinds = [(b.content_type, b.content) for b in blocks]
    assert kinds == [
        (ContentType.TEXT, "Play it."),
        (ContentType.FIGURE, "Figure 3-2 [figure, not yet transcribed]"),
        (ContentType.TEXT, "Now think."),
    ]
    fig = next(b for b in blocks if b.figure)
    assert fig.figure is not None
    assert fig.figure.href == "graphics/a.png"
    assert (fig.figure.width, fig.figure.height) == (200, 120)
    assert fig.figure.media_type == "image/png"
    assert fig.figure.data == png(200, 120)
    assert fig.figure.label == "Figure 3-2"
    assert fig.source_file == "chap_01.xhtml"
    assert fig.section_path == ["Chapter 3"]


def test_marker_flushed_into_its_own_text_block_is_dropped(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p>Play it.</p><table><tr><td>x</td></tr></table><p class="figure">Figure 3-3</p>'
        "<table><tr><td>y</td></tr></table>"
        '<p class="image"><img src="graphics/a.png"/></p>',
        images={"graphics/a.png": png(200, 120)},
    )
    assert not any("Figure 3-3" in b.content for b in blocks if b.content_type == ContentType.TEXT)
    assert [b.figure.label for b in figures(blocks) if b.figure] == ["Figure 3-3"]


def test_caption_after_image_labels_it(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p>Intro.</p><p class="image"><img src="graphics/p.png"/></p>'
        '<p class="caption"><em>Bill Evans and Tony Bennett</em></p><p>After.</p>',
        images={"graphics/p.png": png(300, 200)},
    )
    (fig,) = figures(blocks)
    assert fig.figure is not None
    assert fig.figure.label == "Bill Evans and Tony Bennett"
    assert fig.content == "Bill Evans and Tony Bennett [figure, not yet transcribed]"
    assert not any("Bill Evans" in b.content for b in blocks if b.content_type == ContentType.TEXT)


def test_marker_labels_and_caption_follows_the_placeholder(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p class="figure">Figure 1-1</p><p class="image"><img src="graphics/a.png"/></p>'
        '<p class="caption">Shells</p><p>After.</p>',
        images={"graphics/a.png": png(200, 120)},
    )
    assert [(b.content_type, b.content) for b in blocks] == [
        (ContentType.FIGURE, "Figure 1-1 [figure, not yet transcribed] Shells"),
        (ContentType.TEXT, "After."),
    ]
    fig = blocks[0].figure
    assert fig is not None
    assert (fig.label, fig.caption) == ("Figure 1-1", "Shells")


def test_figcaption_labels_an_image_in_a_figure(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<figure><img src="graphics/a.png"/><figcaption>Shells</figcaption></figure><p>After.</p>',
        images={"graphics/a.png": png(200, 120)},
    )
    assert [(b.content_type, b.content) for b in blocks] == [
        (ContentType.FIGURE, "Shells [figure, not yet transcribed]"),
        (ContentType.TEXT, "After."),
    ]


def test_unlabelled_images_are_numbered_within_the_section(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p>One.</p><p><img src="graphics/a.png"/></p><p>Two.</p>'
        '<p><img src="graphics/b.png"/></p>',
        images={"graphics/a.png": png(200, 120), "graphics/b.png": png(120, 200)},
    )
    assert [b.figure.label for b in figures(blocks) if b.figure] == ["Image 1", "Image 2"]


def test_text_marker_without_class_is_found(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p>Figure 7-1</p><p><img src="graphics/a.png"/></p>',
        images={"graphics/a.png": png(200, 120)},
    )
    (fig,) = figures(blocks)
    assert fig.figure is not None
    assert fig.figure.label == "Figure 7-1"
    assert not any(b.content_type == ContentType.TEXT for b in blocks)


def test_prose_naming_a_figure_labels_it_but_stays(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p>Figure 7-1 shows the scale.</p><p><img src="graphics/a.png"/></p>',
        images={"graphics/a.png": png(200, 120)},
    )
    assert [(b.content_type, b.content) for b in blocks] == [
        (ContentType.TEXT, "Figure 7-1 shows the scale."),
        (ContentType.FIGURE, "Figure 7-1 [figure, not yet transcribed]"),
    ]


def test_a_marker_labels_every_image_in_its_run(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p class="figure">Figure 23-20</p><p class="image"><img src="graphics/a.png"/></p>'
        '<p class="image"><img src="graphics/b.png"/></p>'
        '<p class="caption">Copyright 1959 Fantasy Records</p>'
        '<p class="image"><img src="graphics/c.png"/></p>',
        images={
            "graphics/a.png": png(200, 120),
            "graphics/b.png": png(200, 120),
            "graphics/c.png": png(200, 120),
        },
    )
    labels = [b.figure.label for b in figures(blocks) if b.figure]
    assert labels == ["Figure 23-20"] * 3


def test_prose_between_images_ends_the_run(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p class="figure">Figure 4-1</p><p><img src="graphics/a.png"/></p>'
        '<p>Some prose.</p><p><img src="graphics/b.png"/></p>',
        images={"graphics/a.png": png(200, 120), "graphics/b.png": png(200, 120)},
    )
    assert [b.figure.label for b in figures(blocks) if b.figure] == ["Figure 4-1", "Image 1"]


def test_numbering_carries_across_containers_in_a_section(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<div><p><img src="graphics/a.png"/></p></div>'
        '<div><p><img src="graphics/b.png"/></p></div>',
        images={"graphics/a.png": png(200, 120), "graphics/b.png": png(200, 120)},
    )
    assert [b.figure.label for b in figures(blocks) if b.figure] == ["Image 1", "Image 2"]


def test_image_inside_a_paragraph_splits_text_around_it(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p>Before <img src="graphics/big.png"/> after.</p>',
        images={"graphics/big.png": png(200, 150)},
    )
    assert [(b.content_type, b.content) for b in blocks] == [
        (ContentType.TEXT, "Before"),
        (ContentType.FIGURE, "Image 1 [figure, not yet transcribed]"),
        (ContentType.TEXT, "after."),
    ]


def test_inline_equation_image_stays_out_and_sentence_stays_whole(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p>The value <img src="graphics/eq.png"/> is small.</p>',
        images={"graphics/eq.png": png(300, 28)},
    )
    assert [(b.content_type, b.content) for b in blocks] == [
        (ContentType.TEXT, "The value is small.")
    ]
    assert not any(b.figure for b in blocks)


def test_cover_and_tiny_ornaments_are_skipped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="mnemo.epub._extract")
    blocks = blocks_of(
        tmp_path,
        '<p><img src="cover.png"/></p><p>Text.</p><p><img src="graphics/rule.png"/></p>',
        images={"graphics/rule.png": png(400, 10)},
        cover=png(600, 900),
    )
    assert figures(blocks) == []
    assert [b.content for b in blocks] == ["Text."]
    assert "cover.png: the cover" in caplog.text
    assert "graphics/rule.png: 400x10 is under 64 px" in caplog.text


def test_missing_manifest_item_and_svg_are_skipped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="mnemo.epub._extract")
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200"/>'
    blocks = blocks_of(
        tmp_path,
        '<p><img src="graphics/gone.png"/></p><p><img src="graphics/d.svg"/></p><p>Text.</p>',
        images={"graphics/d.svg": svg},
    )
    assert figures(blocks) == []
    assert [b.content for b in blocks] == ["Text."]
    assert "graphics/gone.png: no manifest item" in caplog.text
    assert "graphics/d.svg: image/svg+xml is not raster" in caplog.text


def test_unreadable_image_is_skipped(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="mnemo.epub._extract")
    blocks = blocks_of(
        tmp_path,
        '<p><img src="graphics/bad.png"/></p><p>Text.</p>',
        images={"graphics/bad.png": b"not a png"},
    )
    assert figures(blocks) == []
    assert "graphics/bad.png: unreadable" in caplog.text


def test_cover_declared_by_epub2_meta_is_skipped(tmp_path: Path) -> None:
    path = create_test_epub(
        chapters=[{"title": "Ch", "content": '<p><img src="graphics/front.png"/></p><p>T.</p>'}],
        output_path=tmp_path / "book.epub",
        images={"graphics/front.png": png(600, 900)},
    )
    book = epub.read_epub(str(path))
    item = book.get_item_with_href("graphics/front.png")
    assert item is not None
    book.add_metadata(None, "meta", "", {"name": "cover", "content": item.get_id()})
    epub.write_epub(str(path), book)
    _, blocks = EPUBParser().parse(path)
    assert figures(blocks) == []


def test_src_is_resolved_relative_to_the_chapter(tmp_path: Path) -> None:
    path = create_test_epub(
        chapters=[
            {
                "title": "Chapter 3",
                "filename": "text/chap.xhtml",
                "content": '<p><img src="../graphics/a.png"/></p>',
            }
        ],
        output_path=tmp_path / "book.epub",
        images={"graphics/a.png": png(200, 120)},
    )
    _, blocks = EPUBParser().parse(path)
    (fig,) = figures(blocks)
    assert fig.figure is not None
    assert fig.figure.href == "graphics/a.png"


def test_prose_holding_an_inline_image_ends_the_run(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p class="figure">Figure 5-1</p><p><img src="graphics/a.png"/></p>'
        '<p>The value <img src="graphics/eq.png"/> is small.</p>'
        '<p><img src="graphics/b.png"/></p>',
        images={
            "graphics/a.png": png(200, 120),
            "graphics/eq.png": png(300, 28),
            "graphics/b.png": png(200, 120),
        },
    )
    assert [b.figure.label for b in figures(blocks) if b.figure] == ["Figure 5-1", "Image 1"]


def test_textless_siblings_stay_in_the_run(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p class="figure">Figure 9-1</p><p><img src="graphics/a.png"/></p>'
        '<span id="page_12"/><br/><p><img src="graphics/b.png"/></p>',
        images={"graphics/a.png": png(200, 120), "graphics/b.png": png(200, 120)},
    )
    labels = [b.figure.label for b in figures(blocks) if b.figure]
    assert labels == ["Figure 9-1", "Figure 9-1"]


def test_captions_below_each_image_label_their_own_image(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p class="image"><img src="graphics/a.png"/></p><p class="caption">Figure 3-1. Foo</p>'
        '<p class="image"><img src="graphics/b.png"/></p><p class="caption">Figure 3-2. Bar</p>',
        images={"graphics/a.png": png(200, 120), "graphics/b.png": png(200, 120)},
    )
    figs = [b.figure for b in figures(blocks) if b.figure]
    assert [(f.label, f.caption) for f in figs] == [("Figure 3-1", "Foo"), ("Figure 3-2", "Bar")]
    assert not any(b.content_type == ContentType.TEXT for b in blocks)


def test_caption_above_its_image_labels_it(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p>Intro.</p><p class="caption">Figure 3-1 Shells</p>'
        '<p class="image"><img src="graphics/a.png"/></p>'
        '<p class="caption">Figure 3-2 Shell voicings</p>'
        '<p class="image"><img src="graphics/b.png"/></p><p>After.</p>',
        images={"graphics/a.png": png(200, 120), "graphics/b.png": png(200, 120)},
    )
    assert [(b.content_type, b.content) for b in blocks] == [
        (ContentType.TEXT, "Intro."),
        (ContentType.FIGURE, "Figure 3-1 [figure, not yet transcribed] Shells"),
        (ContentType.FIGURE, "Figure 3-2 [figure, not yet transcribed] Shell voicings"),
        (ContentType.TEXT, "After."),
    ]


@pytest.mark.parametrize(
    "prose",
    ["Figure out the voicing first.", "Example of a shell voicing.", "Plate tectonics are slow."],
)
def test_words_after_a_marker_word_are_not_a_label(tmp_path: Path, prose: str) -> None:
    blocks = blocks_of(
        tmp_path,
        f'<p>{prose}</p><p><img src="graphics/a.png"/></p>',
        images={"graphics/a.png": png(200, 120)},
    )
    assert [(b.content_type, b.content) for b in blocks] == [
        (ContentType.TEXT, prose),
        (ContentType.FIGURE, "Image 1 [figure, not yet transcribed]"),
    ]


def test_roman_numeral_plate_is_a_label(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p>Plate IV</p><p><img src="graphics/a.png"/></p>',
        images={"graphics/a.png": png(200, 120)},
    )
    assert [(b.content_type, b.content) for b in blocks] == [
        (ContentType.FIGURE, "Plate IV [figure, not yet transcribed]"),
    ]


def texts(blocks: list[ContentBlock]) -> list[str]:
    return [b.content for b in blocks if b.content_type == ContentType.TEXT]


def test_oreilly_heading_caption_labels_the_image(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p>Before.</p><figure><div class="figure"><img src="graphics/a.png"/>'
        '<h6><span class="label">Figure 4-1. </span>Caption</h6></div></figure><p>After.</p>',
        images={"graphics/a.png": png(200, 120)},
    )
    (fig,) = figures(blocks)
    assert fig.figure is not None
    assert (fig.figure.label, fig.figure.caption) == ("Figure 4-1", "Caption")
    assert texts(blocks) == ["Before.", "After."]
    assert all(b.section_path == ["Chapter 3"] for b in blocks)


def test_next_figures_marker_after_an_image_is_not_its_caption(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p><img src="graphics/a.png"/></p><p class="figure">Figure 3-2.</p>'
        '<p><img src="graphics/b.png"/></p>',
        images={"graphics/a.png": png(200, 120), "graphics/b.png": png(200, 120)},
    )
    assert [b.figure.label for b in figures(blocks) if b.figure] == ["Image 1", "Figure 3-2"]
    assert texts(blocks) == []


def test_prose_after_an_image_naming_a_figure_stays_prose(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p><img src="graphics/a.png"/></p><p>Figure 3-2 shows the ring.</p>',
        images={"graphics/a.png": png(200, 120)},
    )
    assert [b.figure.label for b in figures(blocks) if b.figure] == ["Image 1"]
    assert texts(blocks) == ["Figure 3-2 shows the ring."]


def test_marker_outside_the_images_wrapper_labels_it(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p>Before.</p><p class="figure">Figure 5-1</p>'
        '<div class="image"><p><img src="graphics/a.png"/></p></div><p>After.</p>',
        images={"graphics/a.png": png(200, 120)},
    )
    assert [b.figure.label for b in figures(blocks) if b.figure] == ["Figure 5-1"]
    assert texts(blocks) == ["Before.", "After."]


def test_figcaption_outside_the_images_wrapper_labels_it(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<figure><div><img src="graphics/a.png"/></div>'
        "<figcaption>Figure 4-2. Ring</figcaption></figure><p>After.</p>",
        images={"graphics/a.png": png(200, 120)},
    )
    (fig,) = figures(blocks)
    assert fig.figure is not None
    assert (fig.figure.label, fig.figure.caption) == ("Figure 4-2", "Ring")
    assert texts(blocks) == ["After."]


@pytest.mark.parametrize(
    ("marker", "label", "caption"),
    [("Figure 3-2.", "Figure 3-2", ""), ("Figure 3-2. Some caption", "Figure 3-2", "Some caption")],
)
def test_figure_class_marker_splits_label_and_caption(
    tmp_path: Path, marker: str, label: str, caption: str
) -> None:
    blocks = blocks_of(
        tmp_path,
        f'<p class="figure">{marker}</p><p><img src="graphics/a.png"/></p><p>After.</p>',
        images={"graphics/a.png": png(200, 120)},
    )
    (fig,) = figures(blocks)
    assert fig.figure is not None
    assert (fig.figure.label, fig.figure.caption) == (label, caption)
    assert texts(blocks) == ["After."]


def test_numbered_example_block_after_an_image_is_not_its_caption(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p><img src="graphics/a.png"/></p><div class="example"><h5>Example 4-1. Sorting</h5>'
        "<pre>sorted(xs)</pre></div><p>After.</p>",
        images={"graphics/a.png": png(200, 120)},
    )
    assert [b.figure.label for b in figures(blocks) if b.figure] == ["Image 1"]
    assert any("sorted(xs)" in b.content for b in blocks if b.content_type == ContentType.CODE)


def test_image_in_a_table_cell_follows_the_table(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        "<table><tr><th>Chord</th><th>Voicing</th></tr>"
        '<tr><td>D-7</td><td><img src="graphics/a.png"/></td></tr></table><p>After.</p>',
        images={"graphics/a.png": png(200, 120)},
    )
    assert [(b.content_type, b.content) for b in blocks] == [
        (ContentType.TABLE, blocks[0].content),
        (ContentType.FIGURE, "Image 1 [figure, not yet transcribed]"),
        (ContentType.TEXT, "After."),
    ]
    assert "D-7" in blocks[0].content


def test_marker_in_the_images_table_cell_labels_it(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<table><tr><td><img src="graphics/a.png"/><p>Figure 2-4. Shells</p></td>'
        '<td><img src="graphics/b.png"/></td></tr></table>',
        images={"graphics/a.png": png(200, 120), "graphics/b.png": png(200, 120)},
    )
    labelled = [(b.figure.label, b.figure.caption) for b in figures(blocks) if b.figure]
    assert labelled == [("Figure 2-4", "Shells"), ("Image 1", "")]


def test_marker_in_the_images_table_row_labels_it(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<table><tr><td>Figure 5-1</td><td><img src="graphics/a.png"/></td></tr></table>',
        images={"graphics/a.png": png(200, 120)},
    )
    assert [b.figure.label for b in figures(blocks) if b.figure] == ["Figure 5-1"]


def test_image_in_a_heading_keeps_the_heading(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p>Intro.</p><h3>Shell voicings <img src="graphics/a.png"/></h3><p>Body.</p>',
        images={"graphics/a.png": png(200, 120)},
    )
    assert [(b.content_type, b.content) for b in blocks] == [
        (ContentType.TEXT, "Intro."),
        (ContentType.FIGURE, "Image 1 [figure, not yet transcribed]"),
        (ContentType.TEXT, "Body."),
    ]
    assert blocks[1].section_path[-1] == "Shell voicings"
    assert blocks[2].section_path == blocks[1].section_path


def test_tiny_icons_in_headings_and_tables_stay_out(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<h3>Tip <img src="graphics/i.png"/></h3><p>Body.</p>'
        '<table><tr><td>x <img src="graphics/i.png"/></td></tr></table>',
        images={"graphics/i.png": png(16, 16)},
    )
    assert figures(blocks) == []


def test_caption_cell_in_the_images_table_row_labels_it(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<table><tr><td><img src="graphics/a.png"/></td><td class="caption">Shells</td></tr>'
        "</table>",
        images={"graphics/a.png": png(200, 120)},
    )
    assert [b.figure.label for b in figures(blocks) if b.figure] == ["Shells"]


def labelled(blocks: list[ContentBlock]) -> list[tuple[str, str, str]]:
    return [(b.figure.href, b.figure.label, b.figure.caption) for b in figures(blocks) if b.figure]


def test_later_image_with_a_descriptive_caption_is_its_own_figure(tmp_path: Path) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p class="figure"><a id="ch07fig14"/><strong>Figure 7-14</strong></p>'
        '<p class="image"><img src="graphics/a.png"/></p>'
        '<p class="image"><a id="page_47"/><img src="graphics/b.png"/></p>'
        '<p class="caption"><em>Bill Evans and Tony Bennett</em></p>'
        '<p class="creditline1">Photo © by Phil Bray</p>',
        images={"graphics/a.png": png(200, 120), "graphics/b.png": png(200, 120)},
    )
    assert labelled(blocks) == [
        ("graphics/a.png", "Figure 7-14", ""),
        ("graphics/b.png", "Bill Evans and Tony Bennett", ""),
    ]


def test_later_image_with_a_credit_caption_keeps_the_marker(tmp_path: Path) -> None:
    credit = "Copyright 1931 (renewed 1959) Metro-Goldwyn-Mayer, Inc. Used By Permission."
    blocks = blocks_of(
        tmp_path,
        '<p class="figure"><strong>Figure 3-7</strong></p>'
        '<p class="image"><img src="graphics/a.png"/></p>'
        '<p class="image"><img src="graphics/b.png"/></p>'
        f'<p class="caption">{credit}</p>',
        images={"graphics/a.png": png(200, 120), "graphics/b.png": png(200, 120)},
    )
    assert labelled(blocks) == [
        ("graphics/a.png", "Figure 3-7", ""),
        ("graphics/b.png", "Figure 3-7", credit),
    ]


@pytest.mark.parametrize(
    "credit",
    [
        "© 1959 Fantasy Records",
        "(c) 1959 Fantasy Records",
        "Courtesy of the estate",
        "Photo by Phil Bray",
        "Photo © by Phil Bray",
        "Photograph courtesy of the estate",
        "Used by permission of the publisher",
        "Some Music Co. All Rights Reserved.",
        "Reprinted. Used By Permission.",
    ],
)
def test_three_image_run_ending_in_a_credit_keeps_the_marker(tmp_path: Path, credit: str) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p class="figure"><strong>Figure 3-8</strong></p>'
        '<p class="image"><img src="graphics/a.png"/></p>'
        '<p class="image"><img src="graphics/b.png"/></p>'
        '<p class="image"><img src="graphics/c.png"/></p>'
        f'<p class="caption">{credit}</p>',
        images={n: png(200, 120) for n in ("graphics/a.png", "graphics/b.png", "graphics/c.png")},
    )
    assert [label for _, label, _ in labelled(blocks)] == ["Figure 3-8"] * 3


def test_first_image_of_a_run_keeps_the_marker_over_a_descriptive_caption(
    tmp_path: Path,
) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p class="figure"><strong>Figure 7-14</strong></p>'
        '<p class="image"><img src="graphics/a.png"/></p>'
        '<p class="caption">Bill Evans</p>',
        images={"graphics/a.png": png(200, 120)},
    )
    assert labelled(blocks) == [("graphics/a.png", "Figure 7-14", "Bill Evans")]


@pytest.mark.parametrize("caption", ["Photo of Bill Evans at the Vanguard", "Photo: Bill Evans"])
def test_a_caption_describing_a_photo_is_not_a_credit(tmp_path: Path, caption: str) -> None:
    blocks = blocks_of(
        tmp_path,
        '<p class="figure"><strong>Figure 7-14</strong></p>'
        '<p class="image"><img src="graphics/a.png"/></p>'
        '<p class="image"><img src="graphics/b.png"/></p>'
        f'<p class="caption">{caption}</p>',
        images={"graphics/a.png": png(200, 120), "graphics/b.png": png(200, 120)},
    )
    assert [label for _, label, _ in labelled(blocks)] == ["Figure 7-14", caption]
