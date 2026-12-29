"""Tests for the PDF parser."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from pdfminer.layout import LAParams
from pdfminer.psparser import LIT

from mnemo.models import ContentType
from mnemo.parsing import parse_book
from mnemo.parsing.models import ContentBlock
from mnemo.pdf import PdfParser
from mnemo.pdf.glyphs import (
    MATH_PI_GLYPHS,
    GlyphAwareAggregator,
    GlyphNameResourceManager,
    glyph_fixes,
    glyph_names,
)
from mnemo.pdf.headings import (
    bookmark_chapter,
    chapter_number,
    clean_bookmark,
    display_title,
    is_machine_made,
    is_section_bookmark,
    numbered_heading,
    shared_prefix,
)
from tests.fixtures.pdf_factory import (
    ChapterOpening,
    Code,
    Footnote,
    Heading,
    Item,
    LigatureLine,
    Lines,
    PageBreak,
    Para,
    Run,
    Stamp,
    create_blank_pdf,
    create_cyclic_outline_pdf,
    create_landscape_pdf,
    create_ligature_pdf,
    create_named_dest_pdf,
    create_runs_pdf,
    create_test_pdf,
)


@pytest.fixture
def parser() -> PdfParser:
    return PdfParser()


def _block_containing(blocks: list[ContentBlock], needle: str) -> ContentBlock:
    matches = [b for b in blocks if needle in b.content]
    assert len(matches) == 1, f"expected one block containing {needle!r}, got {matches}"
    return matches[0]


class TestPdfMetadata:
    def test_extracts_title_and_split_authors(self, parser: PdfParser, tmp_path: Path) -> None:
        path = create_test_pdf(
            tmp_path / "book.pdf", title="Distributed Systems", author="Alice Smith; Bob Jones"
        )
        book, _ = parser.parse(path)
        assert book.title == "Distributed Systems"
        assert book.authors == ["Alice Smith", "Bob Jones"]

    def test_missing_title_falls_back_to_filename(self, parser: PdfParser, tmp_path: Path) -> None:
        path = create_test_pdf(tmp_path / "2510.25445v1.pdf", title="", author="")
        book, _ = parser.parse(path)
        assert book.title == "2510.25445v1"
        assert book.authors == []

    def test_hash_is_sha256_of_file_bytes(self, parser: PdfParser, tmp_path: Path) -> None:
        path = create_test_pdf(tmp_path / "book.pdf")
        book, _ = parser.parse(path)
        assert book.file_hash == hashlib.sha256(path.read_bytes()).hexdigest()
        assert len(book.id) == 6

    def test_file_not_found(self, parser: PdfParser) -> None:
        with pytest.raises(FileNotFoundError):
            parser.parse(Path("/nonexistent/book.pdf"))

    def test_password_protected_pdf_says_so(self, parser: PdfParser, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="password-protected"):
            parser.parse(create_test_pdf(tmp_path / "locked.pdf", encrypt="secret"))


class TestPdfSections:
    def test_text_lands_under_the_outline_entry_above_it(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        # Chapters 1 and 2 share page 1, so placement depends on y-position, not just page.
        book, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf"))
        assert _block_containing(blocks, "Intro text").section_path == ["Chapter 1: Basics"]
        assert _block_containing(blocks, "Storage engines").section_path == ["Chapter 2: Storage"]
        assert _block_containing(blocks, "Replication keeps").section_path == [
            "Chapter 2: Storage",
            "2.1 Replication",
        ]
        assert book.structure_source == "toc"

    def test_sibling_section_replaces_previous_at_same_level(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items = [
            Heading("Chapter 1"),
            Heading("1.1 First", level=2),
            Para(["First body."]),
            Heading("1.2 Second", level=2),
            Para(["Second body."]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        assert _block_containing(blocks, "Second body").section_path == ["Chapter 1", "1.2 Second"]

    def test_hyperref_named_destinations_resolve(self, parser: PdfParser, tmp_path: Path) -> None:
        # GoTo actions to named destinations: Intro is /XYZ, Methods /FitH, Missing unresolvable.
        book, blocks = parser.parse(create_named_dest_pdf(tmp_path / "paper.pdf"))
        assert book.title == "Named Dest Paper"
        assert book.structure_source == "toc"
        assert _block_containing(blocks, "Intro body").section_path == ["Intro"]
        assert _block_containing(blocks, "Methods body").section_path == ["Methods"]
        # Above every real bookmark; it would pick up "Missing" if that resolved to page top.
        assert _block_containing(blocks, "Preamble").section_path == []

    def test_viewer_rotated_page_keeps_its_text(self, parser: PdfParser, tmp_path: Path) -> None:
        # /Rotate 90 over ordinary content, e.g. a page turned in a PDF viewer.
        items = [Heading("Chapter 1"), Para(["Landscape table notes."])]
        path = create_test_pdf(tmp_path / "wide.pdf", items=items, rotation=90)
        _, blocks = parser.parse(path)
        assert _block_containing(blocks, "Landscape table notes").section_path == ["Chapter 1"]

    def test_landscape_page_keeps_its_text(self, parser: PdfParser, tmp_path: Path) -> None:
        # pdflscape: /Rotate 90 over content pre-rotated to read upright once rotated.
        _, blocks = parser.parse(create_landscape_pdf(tmp_path / "landscape.pdf"))
        assert _block_containing(blocks, "Landscape caption").section_path == ["Chapter 1"]

    def test_unlisted_heading_after_the_outline_starts_a_top_level_section(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items = [
            Heading("Chapter 1"),
            Para(["Chapter text."]),
            Heading("Conclusion", level=2),
            Para(["Closing text.", "Index"]),
            PageBreak(),
            Heading("Glossary", bookmark=False),
            Para(["Axiom: a formal statement."]),
        ]

        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))

        assert _block_containing(blocks, "Closing").section_path == ["Chapter 1", "Conclusion"]
        assert _block_containing(blocks, "Axiom").section_path == ["Glossary"]

    def test_outline_entries_printed_as_sections_nest_under_the_unlisted_chapter(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        # Ontology-Pipeline: its Introduction is unbookmarked, and its sections are top-level.
        items = [
            Heading("Introduction", size=22, bookmark=False),
            Heading("Taxonomy", size=12),
            Para(["Overview of taxonomies."]),
            Heading("Taxonomy history", level=2, size=12),
            Para(["Overview of their history."]),
            PageBreak(),
            Heading("Taxonomy", size=22),
            Para(["Chapter on taxonomies."]),
        ]

        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))

        assert _block_containing(blocks, "Overview of taxonomies").section_path == [
            "Introduction",
            "Taxonomy",
        ]
        assert _block_containing(blocks, "Overview of their").section_path == [
            "Introduction",
            "Taxonomy",
            "Taxonomy history",
        ]
        assert _block_containing(blocks, "Chapter on").section_path == ["Taxonomy"]

    def test_title_page_bookmark_larger_than_its_chapters_does_not_nest_them(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items = [
            Heading("Graph Databases", size=36),
            Para(["Title page."]),
            PageBreak(),
            Heading("Introduction", size=22),
            Para(["Introduction text."]),
            PageBreak(),
            Heading("Data Models", size=22),
            Para(["Models text."]),
        ]

        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))

        assert _block_containing(blocks, "Introduction text").section_path == ["Introduction"]
        assert _block_containing(blocks, "Models text").section_path == ["Data Models"]

    def test_index_bookmarked_after_larger_part_headings_stays_top_level(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items = [
            Heading("Part I", size=40),
            Para(["Part one text."]),
            PageBreak(),
            Heading("Chapter 1", size=22),
            Para(["Chapter one text."]),
            PageBreak(),
            Heading("Part II", size=40),
            Para(["Part two text."]),
            PageBreak(),
            Heading("Index", size=22),
            Para(["Index text."]),
        ]

        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))

        assert _block_containing(blocks, "Index text").section_path == ["Index"]

    def test_unlisted_glossary_found_when_headings_drop_the_chapter_prefix(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items = [
            Heading("Basics", size=22, outline_text="Chapter 1: Basics"),
            Para(["Basics text."]),
            PageBreak(),
            Heading("Replication", size=22, outline_text="Chapter 2: Replication"),
            Para(["Replication text."]),
            PageBreak(),
            Heading("Glossary", size=22, bookmark=False),
            Para(["Axiom: a statement taken as true."]),
        ]

        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))

        assert _block_containing(blocks, "Axiom").section_path == ["Glossary"]

    def test_chapter_label_above_the_title_does_not_set_the_chapter_size(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        # The bookmark lands on a small "CHAPTER 2" label; the title below it is 22pt.
        items = [
            Heading("CHAPTER 1", size=12, outline_text="1. Foundations"),
            Heading("Foundations", size=22, bookmark=False),
            Para(["Foundations text."]),
            PageBreak(),
            Heading("CHAPTER 2", size=12, outline_text="2. Knowledge Graph"),
            Heading("Knowledge Graph", size=22, bookmark=False),
            Para(["Graph text."]),
            Heading("Conclusion", level=2, size=14),
            Para(["Closing text."]),
            Heading("Further reading", size=12, bookmark=False),
            Para(["Reading text."]),
            PageBreak(),
            Heading("Glossary", size=22, bookmark=False),
            Para(["Axiom: a statement taken as true."]),
        ]

        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))

        chapter = ["2. Knowledge Graph"]
        assert _block_containing(blocks, "Graph text").section_path == chapter
        assert _block_containing(blocks, "Reading text").section_path == [*chapter, "Conclusion"]
        assert _block_containing(blocks, "Axiom").section_path == ["Glossary"]

    def test_unlisted_heading_before_the_outline_starts_a_top_level_section(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items = [
            Heading("Foreword", size=22, bookmark=False),
            Para(["Foreword text."]),
            PageBreak(),
            Heading("Chapter 1", size=22),
            Para(["Chapter text."]),
        ]

        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))

        assert _block_containing(blocks, "Foreword text").section_path == ["Foreword"]
        assert _block_containing(blocks, "Chapter text").section_path == ["Chapter 1"]

    def test_unlisted_foreword_before_full_chapter_headings_starts_a_section(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items = [
            Heading("Foreword", size=22, bookmark=False),
            Para(["Foreword text."]),
            PageBreak(),
            Heading("Chapter 1: Basics", size=22),
            Para(["Chapter text."]),
        ]

        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))

        assert _block_containing(blocks, "Foreword text").section_path == ["Foreword"]

    def test_title_page_text_larger_than_chapter_headings_is_not_a_section(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items = [
            Heading("JESSICA TALISMAN", size=36, bookmark=False),
            Para(["Technics Publications."]),
            PageBreak(),
            Heading("Chapter 1", size=22),
            Para(["Chapter text."]),
        ]

        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))

        assert _block_containing(blocks, "Technics").section_path == []

    def test_entry_whose_first_text_is_not_its_heading_stays_top_level(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items = [
            Heading("Chapter 1", size=22),
            Para(["Chapter one text."]),
            PageBreak(),
            Heading("Figure 3 caption", size=11, outline_text="Chapter 2"),
            Para(["Chapter two text."]),
            PageBreak(),
            Heading("Chapter 3", size=22),
            Para(["Chapter three text."]),
        ]

        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))

        assert _block_containing(blocks, "Chapter two").section_path == ["Chapter 2"]

    def test_chapter_headings_of_slightly_different_sizes_stay_top_level(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        # Cracking the Coding Interview sets its part headings between 61.5 and 64pt.
        items = [
            Heading("Chapter 1", size=64),
            Para(["Chapter one text."]),
            PageBreak(),
            Heading("Chapter 2", size=61.5),
            Para(["Chapter two text."]),
        ]

        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))

        assert _block_containing(blocks, "Chapter two").section_path == ["Chapter 2"]

    def test_heading_numeral_alone_does_not_name_its_entry(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items = [
            Heading("Chapter 1", size=22),
            Para(["Chapter one text."]),
            PageBreak(),
            Heading("IV", size=12, outline_text="IV. Before the Interview"),
            Para(["Interview text."]),
        ]

        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))

        assert _block_containing(blocks, "Interview text").section_path == [
            "IV. Before the Interview"
        ]

    def test_broken_outline_falls_back_to_inferred(self, parser: PdfParser, tmp_path: Path) -> None:
        book, blocks = parser.parse(create_cyclic_outline_pdf(tmp_path / "loop.pdf"))
        assert book.structure_source == "inferred"
        assert [(b.content, b.section_path) for b in blocks] == [("Body text.", [])]

    def test_no_outline_is_inferred_with_empty_paths(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        book, blocks = parser.parse(create_test_pdf(tmp_path / "flat.pdf", outline=False))
        assert book.structure_source == "inferred"
        assert blocks
        assert all(b.section_path == [] for b in blocks)


class TestPdfPageFurniture:
    def test_repeated_margin_text_is_dropped(self, parser: PdfParser, tmp_path: Path) -> None:
        items = [
            Heading("Chapter 1"),
            Para(["First page body."]),
            PageBreak(),
            Para(["Second page body."]),
            PageBreak(),
            Para(["Third page body."]),
        ]
        path = create_test_pdf(
            tmp_path / "book.pdf",
            items=items,
            header="C H A P T E R  O N E  \u2022  {page}",
            footer="Licensed to A. Reader. For personal use only.",
        )
        _, blocks = parser.parse(path)
        text = "\n".join(b.content for b in blocks)
        assert "Licensed to" not in text
        assert "C H A P T E R" not in text
        assert all(f"{n} page body" in text for n in ("First", "Second", "Third"))

    def test_bare_page_numbers_are_dropped(self, parser: PdfParser, tmp_path: Path) -> None:
        items = [Para(["Body one."]), PageBreak(), Para(["Body two."])]
        path = create_test_pdf(tmp_path / "book.pdf", items=items, footer="{page}")
        _, blocks = parser.parse(path)
        assert [b.content for b in blocks] == ["Body one.\n\nBody two."]

    def test_margin_text_on_one_page_is_kept(self, parser: PdfParser, tmp_path: Path) -> None:
        # Margin text that doesn't repeat (a first-page copyright line) is content.
        items = [Para(["Abstract."]), Footnote("Copyright 2026 the authors.")]
        items += [PageBreak(), Para(["Body two."]), PageBreak(), Para(["Body three."])]
        path = create_test_pdf(tmp_path / "paper.pdf", items=items)
        _, blocks = parser.parse(path)
        assert "Copyright 2026" in "\n".join(b.content for b in blocks)

    def test_repeated_body_text_is_kept(self, parser: PdfParser, tmp_path: Path) -> None:
        # The same subheading under several chapters is content, not furniture.
        items: list[Item] = []
        for n in range(3):
            items += [Heading(f"Chapter {n}"), Para(["Key terms"]), PageBreak()]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items[:-1]))
        assert sum("Key terms" in b.content for b in blocks) == 3

    def test_roman_page_numbers_are_ignored(self, parser: PdfParser, tmp_path: Path) -> None:
        items = [Para(["Preface one."]), PageBreak(), Para(["Preface two."])]
        path = create_test_pdf(tmp_path / "book.pdf", items=items, header="Contents \u2022 {roman}")
        _, blocks = parser.parse(path)
        assert "Contents" not in "\n".join(b.content for b in blocks)

    def test_one_off_numeric_margin_line_is_kept(self, parser: PdfParser, tmp_path: Path) -> None:
        # Page numbers repeat, but a table row of numbers in the margin is content.
        items = [Para(["Body one."]), Footnote("1024 2048 4096"), PageBreak(), Para(["Body two."])]
        path = create_test_pdf(tmp_path / "book.pdf", items=items, header="{page}")
        _, blocks = parser.parse(path)
        assert "1024 2048 4096" in "\n".join(b.content for b in blocks)

    def test_repeated_code_in_margin_is_kept(self, parser: PdfParser, tmp_path: Path) -> None:
        # A listing's closing brace can land at the foot of several pages.
        items: list[Item] = [Para(["Body one."]), Footnote("}", font="Courier")]
        items += [PageBreak(), Para(["Body two."]), Footnote("}", font="Courier")]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        assert sum(b.content == "}" for b in blocks if b.content_type == ContentType.CODE) == 2

    def test_monospace_slug_with_changing_page_number_is_dropped(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items: list[Item] = [Para(["Body one."]), PageBreak(), Para(["Body two."])]
        items += [PageBreak(), Para(["Body three."])]
        path = create_test_pdf(
            tmp_path / "book.pdf",
            items=items,
            header="X123-Ch01.qxd  3/14/07  2:15 PM  Page {page}",
            header_font="Courier",
        )
        _, blocks = parser.parse(path)
        assert ".qxd" not in "\n".join(b.content for b in blocks)

    def test_monospace_slug_with_roman_page_number_is_dropped(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items: list[Item] = [Para(["Body one."]), PageBreak(), Para(["Body two."])]
        items += [PageBreak(), Para(["Body three."])]
        path = create_test_pdf(
            tmp_path / "book.pdf",
            items=items,
            header="X123-Prelims.qxd  8/02/07  11:05 AM  Page {roman}",
            header_font="Courier",
        )
        _, blocks = parser.parse(path)
        text = "\n".join(b.content for b in blocks)
        assert ".qxd" not in text
        assert "Body two." in text

    def test_repeated_monospace_line_with_unchanging_number_is_kept(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items: list[Item] = [Para(["Body one."]), Footnote("return 0;", font="Courier")]
        items += [PageBreak(), Para(["Body two."]), Footnote("return 0;", font="Courier")]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        assert (
            sum(b.content == "return 0;" for b in blocks if b.content_type == ContentType.CODE) == 2
        )

    @pytest.mark.parametrize(
        ("first", "second"),
        [("case 1:", "case 2:"), ("int i = 0;", "int x = 0;"), ("x[1] = y;", "x[2] = y;")],
    )
    def test_monospace_lines_differing_by_a_number_on_two_pages_are_kept(
        self, parser: PdfParser, tmp_path: Path, first: str, second: str
    ) -> None:
        # A slug recurs on most pages; two code lines alike at the foot of two pages are code.
        items: list[Item] = [Para(["Body one."]), Footnote(first, font="Courier")]
        items += [PageBreak(), Para(["Body two."]), Footnote(second, font="Courier")]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        text = "\n".join(b.content for b in blocks)
        assert first in text
        assert second in text

    def test_proportional_margin_line_never_matches_a_monospace_key(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items: list[Item] = [Para(["Body one."]), Footnote("Step 1 of the proof.")]
        items += [
            PageBreak(),
            Para(["Body two."]),
            Footnote("Step 2 of the proof.", font="Courier"),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        text = "\n".join(b.content for b in blocks)
        assert "Step 1 of the proof." in text
        assert "Step 2 of the proof." in text

    def test_identical_monospace_line_on_four_pages_is_kept(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        # Enough pages to recur as a slug would, but a slug's number changes.
        items: list[Item] = [Para(["Body one."]), Footnote("return 0;", font="Courier")]
        for n in ("two", "three", "four"):
            items += [PageBreak(), Para([f"Body {n}."]), Footnote("return 0;", font="Courier")]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        code = [b for b in blocks if b.content_type == ContentType.CODE]
        assert sum(b.content == "return 0;" for b in code) == 4

    def test_monospace_slug_on_two_pages_is_dropped(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        # A short typesetter file: its "Page N" slug recurs on just one other page.
        items: list[Item] = [Para(["Body one."]), PageBreak(), Para(["Body two."])]
        path = create_test_pdf(
            tmp_path / "book.pdf",
            items=items,
            header="X123-Ch07.qxd  1/2/99  3:04 PM  Page {page}",
            header_font="Courier",
        )
        _, blocks = parser.parse(path)
        text = "\n".join(b.content for b in blocks)
        assert ".qxd" not in text
        assert "Body two." in text

    def test_monospace_lines_ending_in_a_bare_number_on_two_pages_are_kept(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items: list[Item] = [Para(["Body one."]), Footnote("return 1", font="Courier")]
        items += [PageBreak(), Para(["Body two."]), Footnote("return 2", font="Courier")]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        text = "\n".join(b.content for b in blocks)
        assert "return 1" in text
        assert "return 2" in text

    def test_monospace_lines_differing_by_a_number_on_three_pages_are_kept(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items: list[Item] = [Para(["Body one."]), Footnote("return x[0];", font="Courier")]
        for n in (1, 2):
            code = Footnote(f"return x[{n}];", font="Courier")
            items += [PageBreak(), Para([f"Body {n}."]), code]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        text = "\n".join(b.content for b in blocks)
        assert all(f"return x[{n}];" in text for n in range(3))

    @pytest.mark.parametrize("pages", [2, 4])
    def test_monospace_lines_differing_by_a_letter_and_a_number_are_kept(
        self, parser: PdfParser, tmp_path: Path, pages: int
    ) -> None:
        # "x" and "v" are roman numerals only in a slug's "Page iv" tail.
        lines = [f"return {'xv'[n % 2]}[{n}];" for n in range(pages)]
        items: list[Item] = []
        for n, line in enumerate(lines):
            items += [PageBreak()] if n else []
            items += [Para([f"Body {n}."]), Footnote(line, font="Courier")]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        text = "\n".join(b.content for b in blocks)
        assert all(line in text for line in lines)

    def test_monospace_slug_without_a_page_label_on_four_pages_is_dropped(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items: list[Item] = [Para(["Body one."])]
        for n in ("two", "three", "four"):
            items += [PageBreak(), Para([f"Body {n}."])]
        path = create_test_pdf(
            tmp_path / "book.pdf",
            items=items,
            header="X123-Ch01.qxd  3/14/07  2:15 PM  {page}",
            header_font="Courier",
        )
        _, blocks = parser.parse(path)
        text = "\n".join(b.content for b in blocks)
        assert ".qxd" not in text
        assert "Body four." in text

    def test_margin_text_repeated_far_apart_is_kept(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        # Running heads recur on nearby pages; the same line 8 pages later is content.
        items: list[Item] = [Para(["Page 1."]), Footnote("Summary of results.")]
        for n in range(2, 10):
            items += [PageBreak(), Para([f"Page {n}."])]
        items.append(Footnote("Summary of results."))
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        assert "\n".join(b.content for b in blocks).count("Summary of results.") == 2


class TestPdfText:
    def _parse_para(self, parser: PdfParser, tmp_path: Path, lines: list[str]) -> str:
        items = [Heading("Chapter 1"), Para(lines)]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        return _block_containing(blocks, lines[-1].split()[-1]).content

    def test_wrapped_lines_join_with_a_space(self, parser: PdfParser, tmp_path: Path) -> None:
        content = self._parse_para(parser, tmp_path, ["the first line", "and the second"])
        assert "the first line and the second" in content

    def test_loosely_leaded_lines_stay_one_paragraph(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        lines = ["the first line", "and the second", "then a third"]
        items = [Heading("Chapter 1"), Para(lines, leading=18), Para(["Next paragraph."])]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        content = _block_containing(blocks, "third").content
        assert "Chapter 1\n\nthe first line and the second then a third\n\nNext" in content

    def test_lowercase_hyphenation_is_rejoined(self, parser: PdfParser, tmp_path: Path) -> None:
        content = self._parse_para(parser, tmp_path, ["the core con-", "cepts of storage"])
        assert "the core concepts of storage" in content

    def test_compound_hyphen_is_kept(self, parser: PdfParser, tmp_path: Path) -> None:
        content = self._parse_para(parser, tmp_path, ["an LLM-", "driven agent"])
        assert "an LLM-driven agent" in content

    def test_monospace_block_becomes_code_keeping_lines(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        items = [
            Heading("Chapter 1"),
            Para(["Here is an example:"]),
            Code(["def hello():", "    print('hi')"]),
            Para(["Text after the code."]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        code = _block_containing(blocks, "def hello")
        assert code.content_type == ContentType.CODE
        assert code.content == "def hello():\n    print('hi')"
        assert code.section_path == ["Chapter 1"]
        assert _block_containing(blocks, "Text after").content_type == ContentType.TEXT

    def test_positionally_indented_code_stays_one_indented_block(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        lines = ["def hello():", "    print('hi')", "hello()"]
        items = [Heading("Chapter 1"), Code(lines, positional_indent=True)]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        code = _block_containing(blocks, "def hello")
        assert code.content_type == ContentType.CODE
        assert code.content == "def hello():\n    print('hi')\nhello()"

    def test_rotated_margin_stamp_is_dropped(self, parser: PdfParser, tmp_path: Path) -> None:
        items = [Stamp("arXiv:2510.25445v1 [cs.AI] 29 Oct 2025"), Heading("Intro"), Para(["Body."])]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "paper.pdf", items=items))
        assert [b.content for b in blocks] == ["Intro\n\nBody."]

    def test_pdf_without_text_raises(self, parser: PdfParser, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="no extractable text"):
            parser.parse(create_blank_pdf(tmp_path / "scan.pdf"))


class TestContentHash:
    def test_metadata_edit_keeps_content_hash(self, tmp_path: Path):
        original, _ = parse_book(create_test_pdf(tmp_path / "a.pdf"))
        edited, _ = parse_book(
            create_test_pdf(tmp_path / "b.pdf", title="Ontology-Pipeline", author="Someone Else")
        )

        assert original.file_hash != edited.file_hash
        assert original.content_hash == edited.content_hash
        assert original.content_hash is not None

    def test_different_body_changes_content_hash(self, tmp_path: Path):
        one, _ = parse_book(create_test_pdf(tmp_path / "a.pdf"))
        two, _ = parse_book(
            create_test_pdf(tmp_path / "b.pdf", items=[Para(["Entirely different text."])])
        )

        assert one.content_hash != two.content_hash

    def test_epub_gets_content_hash(self):
        book, _ = parse_book(Path("tests/fixtures/sample.epub"))

        assert book.content_hash is not None and len(book.content_hash) == 64


_DEFINITIONS = b"(De\\001 ) 250 (nitions)"


class TestLigatures:
    """Ligature glyphs that some fonts follow with a space drawn over the next letter."""

    def _parse(
        self, parser: PdfParser, tmp_path: Path, lines: list[LigatureLine]
    ) -> list[ContentBlock]:
        _, blocks = parser.parse(create_ligature_pdf(tmp_path / "book.pdf", lines))
        return blocks

    def test_space_drawn_over_the_next_glyph_is_dropped(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        tj = b"(the \\001 ) 250 (ve features, a \\002 ) 250 (ute)"
        blocks = self._parse(parser, tmp_path, [LigatureLine(tj)])
        assert "the five features, a flute" in blocks[0].content

    def test_real_space_after_ligature_is_kept(self, parser: PdfParser, tmp_path: Path) -> None:
        blocks = self._parse(parser, tmp_path, [LigatureLine(b"(a sci-\\001 film)")])
        assert "a sci-fi film" in blocks[0].content

    def test_ligature_at_line_end_keeps_the_line_break(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        lines = [LigatureLine(b"(the core de\\001-)"), LigatureLine(b"(nitions here)")]
        blocks = self._parse(parser, tmp_path, lines)
        assert "the core definitions here" in blocks[0].content

    def test_ligature_chapter_headings_still_size_unlisted_front_matter(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        # A heading that fails to name its entry leaves no chapter size to spot Preface by.
        lines = [
            LigatureLine(b"(Preface)", heading=True),
            LigatureLine(b"(Preface body.)"),
            LigatureLine(_DEFINITIONS, heading=True, bookmark="Definitions"),
            LigatureLine(b"(Chapter one body.)"),
            LigatureLine(b"(Re\\001 ) 250 (nements)", heading=True, bookmark="Refinements"),
            LigatureLine(b"(Chapter two body.)"),
        ]
        blocks = self._parse(parser, tmp_path, lines)
        assert _block_containing(blocks, "Preface body.").section_path == ["Preface"]

    def test_unlisted_ligature_heading_gets_a_clean_section_name(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        lines = [
            LigatureLine(b"(Basics)", heading=True, bookmark="Basics"),
            LigatureLine(b"(Basics body.)"),
            LigatureLine(b"(Stores)", heading=True, bookmark="Stores"),
            LigatureLine(b"(Stores body.)"),
            LigatureLine(_DEFINITIONS, heading=True),
            LigatureLine(b"(Glossary body.)"),
        ]
        blocks = self._parse(parser, tmp_path, lines)
        assert _block_containing(blocks, "Glossary body.").section_path == ["Definitions"]

    def test_ligature_in_a_bookmark_title_is_spelled_out(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        lines = [
            LigatureLine(b"(Basics)", heading=True, bookmark="Basics"),
            LigatureLine(b"(Basics body.)"),
            LigatureLine(_DEFINITIONS, heading=True, bookmark="De\ufb01nitions"),
            LigatureLine(b"(Definitions body.)"),
        ]
        blocks = self._parse(parser, tmp_path, lines)
        assert _block_containing(blocks, "Definitions body.").section_path == ["Definitions"]

    def test_unlisted_heading_word_cap_counts_words_not_stray_spaces(
        self, parser: PdfParser, tmp_path: Path
    ) -> None:
        # Seven words; each stray space would count as one more, past the eight-word cap.
        heading = b"(The De\\001 ) 250 (nitions of Some Signi\\001 ) 250 (cant Terms Used)"
        lines = [
            LigatureLine(b"(Basics)", heading=True, bookmark="Basics"),
            LigatureLine(b"(Basics body.)"),
            LigatureLine(b"(Stores)", heading=True, bookmark="Stores"),
            LigatureLine(b"(Stores body.)"),
            LigatureLine(heading, heading=True),
            LigatureLine(b"(Glossary body.)"),
        ]
        blocks = self._parse(parser, tmp_path, lines)
        path = _block_containing(blocks, "Glossary body.").section_path
        assert path == ["The Definitions of Some Significant Terms Used"]


_PROSE = (
    "The committee reviewed the proposal at length and agreed that the schedule was realistic, "
    "provided that the supporting teams were consulted before any commitments were made to "
    "the wider organisation, and that the budget was revisited once estimates had settled."
)
_BODY = [Run(72, 600 - 14 * i, _PROSE) for i in range(5)]


def _all_text(blocks: list[ContentBlock]) -> str:
    return "".join(b.content for b in blocks)


class TestPdfMathGlyphs:
    def test_pi_glyphs_become_unicode(self, parser, tmp_path):
        runs = [Run(72, 700, "x "), Run(84, 700, "\x01\x03\x04\x02\x06\x07", font="F2")]
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "m.pdf", [runs + _BODY]))
        assert "=θ∂+−υ" in "".join(b.content for b in blocks).replace(" ", "")

    def test_unknown_pi_glyph_is_dropped(self, parser, tmp_path):
        runs = [Run(72, 700, "a"), Run(80, 700, "\x05", font="F2"), Run(88, 700, "b")]
        text = _all_text(parser.parse(create_runs_pdf(tmp_path / "m.pdf", [runs + _BODY]))[1])
        assert "(cid:" not in text

    def test_other_font_keeps_cid_placeholder(self, parser, tmp_path):
        runs = [Run(72, 700, "\x01", font="F3")]
        text = _all_text(parser.parse(create_runs_pdf(tmp_path / "m.pdf", [runs + _BODY]))[1])
        assert "(cid:1)" in text

    def test_symbol_font_without_an_encoding_reads_its_degree_sign(self, parser, tmp_path):
        runs = [Run(72, 700, "20 "), Run(85, 700, "\xb0", font="F11"), Run(89, 700, "C")]
        text = _all_text(parser.parse(create_runs_pdf(tmp_path / "m.pdf", [runs + _BODY]))[1])
        assert "°" in text
        assert "(cid:" not in text

    def test_pi_font_without_differences_drops_glyphs(self, parser, tmp_path):
        runs = [Run(72, 700, "\x01\x02", font="F4")]
        text = _all_text(parser.parse(create_runs_pdf(tmp_path / "m.pdf", [runs + _BODY]))[1])
        assert "(cid:" not in text

    @pytest.mark.parametrize(
        ("font", "codes", "expected"),
        [
            # The glyph names say =, κ and a space; the ToUnicode map says 5, ! and a space.
            ("F6", "\x01\x02\x04\x01", "a=κ =b"),
            # An unknown numbered glyph is dropped, not read as the map's "7".
            ("F6", "\x01\x03\x01", "a==b"),
            # Glyphs named, or coded, by the key that types them.
            ("F7", "\x01", "aρb"),
            ("F8", ":M#", "a→⇆≡b"),
            # A key the table lacks keeps its own reading.
            ("F7", "\x02", "aQb"),
            ("F8", "Z", "aZb"),
            # A map that is right stays in charge.
            ("F9", "\x05", "a∆b"),
            ("F10", "\x06", "agb"),
        ],
    )
    def test_glyph_identity_beats_a_wrong_character_map(
        self, parser, tmp_path, font, codes, expected
    ):
        end = 77 + 6 * len(codes)
        runs = [Run(72, 700, "a"), Run(77, 700, codes, font=font), Run(end, 700, "b")]
        text = _all_text(parser.parse(create_runs_pdf(tmp_path / "m.pdf", [runs + _BODY]))[1])
        assert expected in text

    def test_unreadable_name_is_not_read_as_the_key_at_its_code(self):
        standard = {58: ":", 97: "a", 98: "b", 99: "c"}
        oblique = {97: "H11005", 98: "H99999", 99: "H9251"}
        fixes = glyph_fixes("ABCDEF+MathematicalPiOneOblique", oblique, standard)
        assert fixes == {97: "=", 98: "", 99: "α"}
        assert glyph_fixes("ABCDEF+ProgressivePi", {58: "G12"}, {58: ":"}) == {}
        # A readable name still stands for its key.
        assert glyph_fixes("ABCDEF+ProgressivePi", {2: "colon"}, {}) == {2: "→"}

    def test_undecodable_glyph_name_still_takes_up_its_code(self):
        differences = [1, LIT(b"\xff\xfe"), LIT("H11005"), LIT("H9260")]
        names = glyph_names({"Encoding": {"Differences": differences}})
        assert names == {2: "H11005", 3: "H9260"}

    def test_cid_symbol_font_keeps_its_placeholder(self):
        # A CID font's 176 is a glyph index, not a Symbol code.
        resources = GlyphNameResourceManager()
        spec = {"Subtype": LIT("CIDFontType2"), "BaseFont": LIT("ABCDEF+Symbol")}
        font = resources.get_font(None, spec)
        device = GlyphAwareAggregator(resources, LAParams())
        assert device.handle_undefined_char(font, 176) == "(cid:176)"

    def test_table_holds_the_glyphs_seen_in_print(self):
        assert len(MATH_PI_GLYPHS) == 87
        assert MATH_PI_GLYPHS["H11601"] == "∼"
        assert MATH_PI_GLYPHS["H11005"] == "="
        assert MATH_PI_GLYPHS["H9271"] == "υ"
        assert MATH_PI_GLYPHS["H11088"] == "⩽"


class TestPdfMachineMadeBookmarks:
    def test_machine_made_bookmark_takes_the_printed_chapter_title(self, parser, tmp_path):
        items: list[Item] = [
            ChapterOpening("1", "Clouds and Rain", "X123-Ch01"),
            Para(["Body one."]),
            PageBreak(),
            ChapterOpening("2", "Snow and Ice", "X123-Ch02"),
            Para(["Body two."]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Body one").section_path == ["1. Clouds and Rain"]
        assert _block_containing(blocks, "Body two").section_path == ["2. Snow and Ice"]
        # The bare chapter number is part of the opening, not a section of its own.
        assert {tuple(b.section_path) for b in blocks} == {
            ("1. Clouds and Rain",),
            ("2. Snow and Ice",),
        }

    def test_front_matter_bookmark_is_cleaned_not_renamed(self, parser, tmp_path):
        items: list[Item] = [
            ChapterOpening(None, "Big Book Title", "X123-Prelims", title_size=42),
            Para(["Front text."]),
            PageBreak(),
            ChapterOpening("1", "Basics", "X123-Ch01"),
            Para(["Body one."]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Front text").section_path == ["Prelims"]
        assert _block_containing(blocks, "Body one").section_path == ["1. Basics"]

    def test_chapter_bookmark_without_a_heading_becomes_chapter_n(self, parser, tmp_path):
        # Two bookmarks so a shared prefix exists; the second page has body text only.
        items: list[Item] = [
            ChapterOpening("1", "Basics", "X123-Ch01"),
            Para(["Body one."]),
            PageBreak(),
            ChapterOpening(None, "", "X123-Ch03"),
            Para(["Body three."]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Body three").section_path == ["Chapter 3"]

    def test_paragraph_above_a_smaller_caption_is_not_a_title(self, parser, tmp_path):
        lines = ["First line of body.", "Second line.", "Third line.", "Fourth line."]
        items: list[Item] = [
            ChapterOpening(None, "", "X123-Ch03"),
            Para(lines),
            Heading("A small caption", bookmark=False, size=8),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Fourth line").section_path == ["Chapter 3"]

    def test_numbered_titles_without_a_job_code_keep_their_names(self, parser, tmp_path):
        items: list[Item] = [
            Heading("Lab-01"),
            Para(["Lab one text."]),
            PageBreak(),
            Heading("Lab-02"),
            Para(["Lab two text."]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Lab one").section_path == ["Lab-01"]
        assert _block_containing(blocks, "Lab two").section_path == ["Lab-02"]

    def test_footnote_marker_is_dropped_from_the_printed_title(self, parser, tmp_path):
        items: list[Item] = [
            ChapterOpening("1", "Clouds and Rain", "X123-Ch01", marker="1"),
            Para(["Body one."]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Body one").section_path == ["1. Clouds and Rain"]

    def test_small_bare_number_near_the_opening_is_not_the_chapter_number(self, parser, tmp_path):
        items: list[Item] = [
            ChapterOpening(None, "Wind", "X123-Ch05"),
            Para(["Body five."]),
            Para(["12"]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Body five").section_path == ["5. Wind"]

    def test_lone_machine_made_bookmark_keeps_its_name(self, parser, tmp_path):
        items: list[Item] = [ChapterOpening(None, "Whatever", "X123-Index"), Para(["Index text."])]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Index text").section_path == ["X123-Index"]

    def test_child_bookmarks_follow_the_renamed_chapter(self, parser, tmp_path):
        items: list[Item] = [
            ChapterOpening("1", "Basics", "X123-Ch01"),
            Para(["Body one."]),
            Heading("1.1 Terms", level=2),
            Para(["Terms text."]),
            PageBreak(),
            ChapterOpening("2", "Storage", "X123-Ch02"),
            Para(["Body two."]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Terms text").section_path == ["1. Basics", "1.1 Terms"]


class TestBookmarkNames:
    def test_is_machine_made(self):
        assert is_machine_made("X123-Ch01")
        assert is_machine_made("x123_prelims")
        assert not is_machine_made("Chapter 1: Basics")
        assert not is_machine_made("Prelims")

    def test_shared_prefix(self):
        assert shared_prefix(["X123-Ch01", "X123-Ch02", "X123-Index"]) == "X123-"
        assert shared_prefix(["X123-Ch01"]) == ""
        assert shared_prefix(["X123-Ch01", "Preface"]) == ""
        # A letters-only prefix is part of an ordinary title, not a job code.
        assert shared_prefix(["Lab-01", "Lab-02"]) == ""

    def test_clean_bookmark(self):
        assert clean_bookmark("X123-Ch06.qxd", "X123-") == "Chapter 6"
        assert clean_bookmark("X123-Prelims", "X123-") == "Prelims"
        assert clean_bookmark("X123-Index.qxd", "X123-") == "Index"
        assert clean_bookmark("X123-Index", "") == "X123-Index"

    def test_bookmark_chapter(self):
        assert bookmark_chapter("X123-Ch02") == "2"
        assert bookmark_chapter("X123_chapter10.pdf") == "10"
        assert bookmark_chapter("X123-Index") is None

    def test_display_title(self):
        assert display_title("X123-Ch02", "X123-", None, "Storage") == "2. Storage"
        assert display_title("X123-Ch02", "X123-", "7", "Storage") == "7. Storage"
        assert display_title("X123-Ch02", "X123-", None, None) == "Chapter 2"
        assert display_title("X123-Prelims", "X123-", None, "Big Book Title") == "Prelims"

    def test_chapter_number(self):
        assert chapter_number("Chapter 3: Storage", None) == "3"
        assert chapter_number("4. Storage", None) == "4"
        assert chapter_number("Storage", "5") == "5"
        assert chapter_number("Basics", None) is None

    def test_is_section_bookmark(self):
        assert is_section_bookmark("2.1 Logs")
        assert is_section_bookmark("2.1")
        assert is_section_bookmark("3.2.1")
        assert not is_section_bookmark("X123-Tables")

    def test_numbered_heading(self):
        assert numbered_heading("2.1 Counting Raindrops", "2") == 2
        assert numbered_heading("2.1.3 Droplets", "2") == 3
        assert numbered_heading("2.10 Summary", "2") == 2
        assert numbered_heading("12.1 Elsewhere", "2") is None
        assert numbered_heading("2.1 lowercase start", "2") is None
        assert numbered_heading("2.1.1.1 Too Deep", "2") is None
        assert numbered_heading("2. Clouds and Rain", "2") is None


# Every fixture carries more 11pt body text than larger type, so 11pt is the page's body size.
_FILLER = "Body text long enough to outweigh the larger heading type on this page."


class TestPdfInferredSections:
    def _chapter(self, *body: Item) -> list[Item]:
        return [ChapterOpening("2", "Clouds and Rain", "X123-Ch02"), Para([_FILLER]), *body]

    def test_numbered_heading_sharing_a_box_starts_a_section(self, parser, tmp_path):
        items = self._chapter(
            Para(["Chapter intro text."]),
            Lines(
                [
                    ("2.1 Counting Raindrops on a Window", 16),
                    ("Pane", 16),
                    ("This part explains how the tally is kept.", 11),
                ]
            ),
        )
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Chapter intro").section_path == ["2. Clouds and Rain"]
        assert _block_containing(blocks, "tally is kept").section_path == [
            "2. Clouds and Rain",
            "2.1 Counting Raindrops on a Window Pane",
        ]

    def test_level_three_heading_nests_under_level_two(self, parser, tmp_path):
        items = self._chapter(
            Lines([("2.1 Alpha", 16), ("The alpha body sits under the first section.", 11)]),
            Lines([("2.1.1 Beta", 13), ("The beta body sits under the subsection.", 11)]),
        )
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "alpha body").section_path == [
            "2. Clouds and Rain",
            "2.1 Alpha",
        ]
        assert _block_containing(blocks, "beta body").section_path == [
            "2. Clouds and Rain",
            "2.1 Alpha",
            "2.1.1 Beta",
        ]

    def test_level_three_heading_without_a_level_two_does_not_nest(self, parser, tmp_path):
        items = self._chapter(
            Lines([("2.1.1 Beta", 13), ("The beta body sits under the subsection.", 11)]),
            Lines([("2.1.2 Gamma", 13), ("The gamma body sits under its sibling.", 11)]),
        )
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "gamma body").section_path == [
            "2. Clouds and Rain",
            "2.1.2 Gamma",
        ]

    def test_two_digit_section_number_is_a_section(self, parser, tmp_path):
        items = self._chapter(Lines([("2.10 Summary", 16), ("Summary body.", 11)]))
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Summary body").section_path[-1] == "2.10 Summary"

    def test_bare_number_without_a_title_is_not_the_chapter_number(self, parser, tmp_path):
        # The opening page holds only a stray "7"; the bookmark's chapter 3 still counts.
        items: list[Item] = [
            ChapterOpening(None, "", "X123-Ch03"),
            Para(["7"]),
            PageBreak(),
            Para([_FILLER]),
            Lines([("3.1 Hail", 16), ("Hail body.", 11)]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Hail body").section_path == ["Chapter 3", "3.1 Hail"]

    def test_heading_in_its_own_box_starts_a_section(self, parser, tmp_path):
        items = self._chapter(Heading("2.2 Rainfall", size=16, bookmark=False), Para(["Rain."]))
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Rain.").section_path == [
            "2. Clouds and Rain",
            "2.2 Rainfall",
        ]

    def test_footnote_markers_at_three_quarter_size_are_dropped(self, parser, tmp_path):
        runs = [
            Run(72, 700, "Clouds and Rain", size=24),
            Run(233, 706, "1", size=18),
            Run(72, 650, "2.1 Alpha", size=16),
            Run(136, 655, "5", size=12),
            *_BODY,
        ]
        outline = [("X123-Ch02", 0, 770)]
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "m.pdf", [runs], outline=outline))
        assert blocks[-1].section_path == ["2. Clouds and Rain", "2.1 Alpha"]

    def test_lettered_run_in_subhead_stays_body_text(self, parser, tmp_path):
        items = self._chapter(
            Lines([("2.1 Droplets", 16), ("a. Small puddles", 16), ("Droplet body text.", 11)])
        )
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "a. Small puddles").section_path == [
            "2. Clouds and Rain",
            "2.1 Droplets",
        ]

    @pytest.mark.parametrize(
        ("before", "x", "after"), [("2.1 The CO", 146, " Budget"), ("2.1 Sources of CO", 189, "")]
    )
    def test_heading_keeps_a_subscript_in_its_title(self, parser, tmp_path, before, x, after):
        runs = [
            Run(72, 700, "Clouds and Rain", size=24),
            Run(72, 650, before, size=16),
            Run(x, 646, "2", size=11),
            *([Run(x + 6, 650, after, size=16)] if after else []),
            *_BODY,
        ]
        outline = [("X123-Ch02", 0, 770)]
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "m.pdf", [runs], outline=outline))
        title = f"{before}2{after}"
        block = _block_containing(blocks, title)
        assert block.section_path == ["2. Clouds and Rain", title]

    def test_raised_footnote_marker_mid_title_is_dropped(self, parser, tmp_path):
        runs = [
            Run(72, 700, "Clouds and Rain", size=24),
            Run(72, 650, "2.1 The Glow", size=16),
            Run(161, 656, "5", size=12),
            Run(167, 650, " Function", size=16),
            *_BODY,
        ]
        outline = [("X123-Ch02", 0, 770)]
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "m.pdf", [runs], outline=outline))
        block = _block_containing(blocks, "Function")
        assert "2.1 The Glow5 Function" in block.content
        assert block.section_path == ["2. Clouds and Rain", "2.1 The Glow Function"]

    def test_small_type_page_does_not_lower_the_body_size(self, parser, tmp_path):
        references = [(f"Reference {n}: a source listed in small type.", 8) for n in range(5)]
        items = self._chapter(
            Para([_FILLER] * 6),
            PageBreak(),
            Lines([*references, ("2.3 The Next Thing", 11)]),
        )
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "The Next Thing").section_path == ["2. Clouds and Rain"]

    def test_machine_made_child_bookmark_does_not_block_inference(self, parser, tmp_path):
        items: list[Item] = [
            ChapterOpening("3", "Wind", "X123-Ch03"),
            Para([_FILLER]),
            Lines([("3.1 Gusts", 16), ("Gust body.", 11)]),
            Heading("X123-Tables", level=2),
            Para(["Table body.", _FILLER]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Gust body").section_path == ["3. Wind", "3.1 Gusts"]
        assert _block_containing(blocks, "Table body").section_path == ["3. Wind", "X123-Tables"]

    def test_body_size_numbered_line_is_not_a_section(self, parser, tmp_path):
        items = self._chapter(Para(["2.2 Items in a list stay text."]))
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Items in a list").section_path == ["2. Clouds and Rain"]

    def test_heading_numbered_for_another_chapter_is_not_a_section(self, parser, tmp_path):
        items = self._chapter(Lines([("3.1 Elsewhere Entirely", 16), ("Cross body.", 11)]))
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Cross body").section_path == ["2. Clouds and Rain"]

    def test_large_numbered_text_in_the_margin_is_not_a_section(self, parser, tmp_path):
        items = self._chapter(Para(["More body."]), Footnote("2.3 Margin Words 7", size=16))
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert "Margin Words" in "".join(b.content for b in blocks)
        assert all(len(b.section_path) == 1 for b in blocks)

    def test_inferred_section_ends_at_the_next_chapter(self, parser, tmp_path):
        items = self._chapter(Lines([("2.1 Alpha", 16), ("Alpha body.", 11)]))
        items += [PageBreak(), ChapterOpening("3", "Wind", "X123-Ch03"), Para([_FILLER])]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Alpha body").section_path[-1] == "2.1 Alpha"
        assert {tuple(b.section_path) for b in blocks if "outweigh" in b.content} == {
            ("2. Clouds and Rain",),
            ("3. Wind",),
        }

    def test_outline_with_section_bookmarks_takes_no_inferred_sections(self, parser, tmp_path):
        items = [
            Heading("Chapter 2: Storage"),
            Para(["Intro.", _FILLER]),
            Heading("2.1 Logs", level=2),
            Para(["Log body."]),
            Heading("2.2 Extra", size=16, bookmark=False),
            Para(["Extra body."]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Extra body").section_path == [
            "Chapter 2: Storage",
            "2.1 Logs",
        ]

    def test_chapter_with_section_bookmarks_infers_none_before_them(self, parser, tmp_path):
        items = [
            Heading("Chapter 2: Storage"),
            Para(["Intro.", _FILLER]),
            Lines([("2.1 Overview", 16), ("Overview body.", 11)]),
            Heading("2.2 Logs", level=2),
            Para(["Log body."]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Overview body").section_path == ["Chapter 2: Storage"]

    def test_mixed_outline_takes_no_inferred_sections(self, parser, tmp_path):
        items: list[Item] = [
            Heading("Chapter 1: Basics"),
            Para(["Intro.", _FILLER]),
            Heading("1.1 Terms", level=2),
            Para(["Terms body.", _FILLER]),
            PageBreak(),
            Heading("Chapter 2: Storage"),
            Para(["Storage intro.", _FILLER]),
            Lines([("2.1 Logs", 16), ("Log body.", 11)]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Log body").section_path == ["Chapter 2: Storage"]

    def test_bare_number_child_bookmarks_are_real_sections(self, parser, tmp_path):
        items: list[Item] = [
            Heading("Chapter 2: Storage"),
            Para(["Intro.", _FILLER]),
            Heading("2.1 Logs", level=2, outline_text="2.1"),
            Para(["Log body.", _FILLER]),
            Heading("2.2 Trees", level=2, outline_text="2.2"),
            Para(["Tree body.", _FILLER]),
            PageBreak(),
            Heading("Chapter 3: Ports"),
            Para(["Ports intro.", _FILLER]),
            Lines([("3.1 Sockets", 16), ("Socket body.", 11)]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Tree body").section_path == ["Chapter 2: Storage", "2.2"]
        assert _block_containing(blocks, "Socket body").section_path == ["Chapter 3: Ports"]

    def test_flat_outline_section_entry_is_not_a_chapter(self, parser, tmp_path):
        # A same-size top-level "1.1" bookmark is its own entry, not a chapter to infer under.
        items = [
            Heading("Chapter 1"),
            Para(["Chapter body.", _FILLER]),
            Heading("1.1 First"),
            Para(["First body.", _FILLER]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "First body").section_path == ["1.1 First"]

    def test_chapter_without_known_number_gets_no_inferred_sections(self, parser, tmp_path):
        items = [
            Heading("Basics", size=24),
            Para(["Intro.", _FILLER]),
            Lines([("1.1 Foo Bar", 16), ("Foo body.", 11)]),
        ]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Foo body").section_path == ["Basics"]


_PARA_LINE = "the committee reviewed the proposal at length and agreed the schedule"
_PARA_ABOVE = [Run(72, 760 - 14 * i, f"Above {_PARA_LINE}") for i in range(4)]
_PARA_BELOW = [Run(72, 640 - 14 * i, f"Below {_PARA_LINE}") for i in range(4)]
# d/dt = ∂/∂t + u (1.3), one box per fragment as typesetters place them.
_EQUATION = [
    Run(160, 690, "d"),
    Run(160, 676, "dt"),
    Run(175, 683, "\x01", font="F2"),
    Run(190, 690, "\x04", font="F2"),
    Run(190, 676, "\x04", font="F2"),
    Run(196, 676, "t"),
    Run(205, 683, "\x02", font="F2"),
    Run(218, 683, "u"),
    Run(320, 683, "(1.3)"),
]


# Ends at x 339, so the flush-right equation number sits inside the left column.
_LEFT_COLUMN = "Left column text set beside the displayed equation, long enough so"


def _math(blocks: list[ContentBlock]) -> list[ContentBlock]:
    return [b for b in blocks if b.content_type == ContentType.MATH]


class TestPdfEquations:
    def test_display_equation_becomes_one_math_block(self, parser, tmp_path):
        page = _PARA_ABOVE + _EQUATION + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert [b.content for b in _math(blocks)] == ["d/dt = ∂/∂t + u (1.3)"]
        assert _block_containing(blocks, "Below").content_type == ContentType.TEXT

    def test_equation_in_symbol_font_groups_without_the_pi_table(self, parser, tmp_path):
        equation = [
            Run(160, 690, "d"),
            Run(160, 676, "dt"),
            Run(175, 683, "="),
            Run(190, 690, "\xb6", font="F5"),
            Run(190, 676, "\xb6", font="F5"),
            Run(195, 676, "t"),
            Run(205, 683, "+ u"),
            Run(320, 683, "(1.3)"),
        ]
        page = _PARA_ABOVE + equation + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert [b.content for b in _math(blocks)] == ["d/dt = ∂/∂t + u (1.3)"]

    def test_symbol_glyph_alone_makes_a_short_line_math(self, parser, tmp_path):
        equation = [Run(160, 683, "\xb6", font="F5"), Run(165, 683, "u = 0")]
        page = _PARA_ABOVE + equation + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert [b.content for b in _math(blocks)] == ["∂u = 0"]

    def test_inline_symbol_stays_in_its_sentence(self, parser, tmp_path):
        runs = [
            Run(72, 700, "Above the angle "),
            Run(141, 700, "\x03", font="F2"),
            Run(148, 700, " grows as the committee reviewed the proposal at length"),
            *[Run(72, 686 - 14 * i, f"Next {_PARA_LINE}") for i in range(3)],
        ]
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [runs]))
        assert not _math(blocks)
        assert "θ" in _block_containing(blocks, "Above the angle").content

    def test_short_rows_with_ascii_equals_are_not_math(self, parser, tmp_path):
        rows = [Run(160, 690 - 14 * i, text) for i, text in enumerate(["a = 1", "b = 2", "c = 3"])]
        page = _PARA_ABOVE + rows + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert not _math(blocks)

    def test_short_two_line_code_stays_code(self, parser, tmp_path):
        items = [Heading("Chapter 1"), Para(["Set:"]), Code(["a = 1", "b = 2"]), Para(["Done."])]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "c.pdf", items=items))
        assert not _math(blocks)
        assert _block_containing(blocks, "a = 1").content_type == ContentType.CODE

    def test_body_text_beside_an_equation_stays_text(self, parser, tmp_path):
        left = _LEFT_COLUMN
        right = "right column text that runs beside the equation"
        page = [
            *[Run(72, 760 - 14 * i, left) for i in range(4)],
            *_EQUATION,
            *[Run(72, 640 - 14 * i, left) for i in range(4)],
            *[Run(357, 720 - 14 * i, right) for i in range(6)],
        ]
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert [b.content for b in _math(blocks)] == ["d/dt = ∂/∂t + u (1.3)"]
        assert _block_containing(blocks, "right column").content_type == ContentType.TEXT
        assert not any("right" in b.content for b in _math(blocks))

    def test_equations_side_by_side_in_two_columns_stay_apart(self, parser, tmp_path):
        right = "right column text that runs beside the equation"
        right_equation = [
            Run(400, 690, "\x04", font="F2"),
            Run(400, 676, "\x04", font="F2"),
            Run(406, 676, "y"),
            Run(520, 683, "(2.4)"),
        ]
        page = [
            *[Run(72, 760 - 14 * i, _LEFT_COLUMN) for i in range(4)],
            *[Run(357, 760 - 14 * i, right) for i in range(4)],
            *_EQUATION,
            *right_equation,
            *[Run(72, 640 - 14 * i, _LEFT_COLUMN) for i in range(4)],
            *[Run(357, 640 - 14 * i, right) for i in range(4)],
        ]
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert [b.content for b in _math(blocks)] == ["d/dt = ∂/∂t + u (1.3)", "∂/∂y (2.4)"]

    def test_two_short_ascii_rows_stay_text(self, parser, tmp_path):
        rows = [Run(160, 690, "a = 1"), Run(160, 676, "b = 2")]
        page = _PARA_ABOVE + rows + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert not _math(blocks)
        assert "a = 1" in _block_containing(blocks, "b = 2").content

    def test_contents_style_number_pair_stays_text(self, parser, tmp_path):
        page = _PARA_ABOVE + [Run(400, 690, "48"), Run(400, 676, "51")] + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert not _math(blocks)

    def test_sentence_with_a_pi_equals_stays_text(self, parser, tmp_path):
        sentence = [
            Run(160, 683, "Solving, we obtain x "),
            Run(244, 683, "\x01", font="F2"),
            Run(251, 683, " 7 m."),
        ]
        page = _PARA_ABOVE + sentence + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert not _math(blocks)

    def test_short_prose_with_a_greek_letter_stays_text(self, parser, tmp_path):
        sentence = [
            Run(160, 683, "the angle "),
            Run(200, 683, "\x03", font="F2"),
            Run(206, 683, " grows"),
        ]
        page = _PARA_ABOVE + sentence + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert not _math(blocks)
        assert "θ" in _block_containing(blocks, "the angle").content

    def test_equations_in_opposite_columns_without_a_paragraph_above_stay_apart(
        self, parser, tmp_path
    ):
        right = "right column text that runs below the equation"
        page = [
            Run(160, 690, "\x04", font="F2"),
            Run(160, 676, "\x04", font="F2"),
            Run(166, 676, "t"),
            Run(280, 683, "(1.1)"),
            Run(400, 690, "\x04", font="F2"),
            Run(400, 676, "\x04", font="F2"),
            Run(406, 676, "y"),
            Run(520, 683, "(2.4)"),
            *[Run(72, 640 - 14 * i, _LEFT_COLUMN) for i in range(4)],
            *[Run(357, 640 - 14 * i, right) for i in range(4)],
        ]
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert sorted(b.content for b in _math(blocks)) == ["∂/∂t (1.1)", "∂/∂y (2.4)"]

    def test_numbered_heading_with_a_greek_letter_stays_a_heading(self, parser, tmp_path):
        runs = [
            Run(72, 700, "Clouds and Rain", size=24),
            Run(72, 650, "2.1 The ", size=16),
            Run(127, 650, "\x03", font="F2", size=16),
            Run(137, 650, " Balance", size=16),
            *_BODY,
        ]
        outline = [("X123-Ch02", 0, 770)]
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "m.pdf", [runs], outline=outline))
        assert not _math(blocks)
        assert blocks[-1].section_path == ["2. Clouds and Rain", "2.1 The θ Balance"]

    # Crosses the page midline (x 306), as a one-column display equation does.
    _CENTRED = [
        Run(220, 690, "d"),
        Run(220, 676, "dt"),
        Run(240, 683, "\x01", font="F2"),
        Run(300, 690, "\x04", font="F2"),
        Run(300, 676, "\x04", font="F2"),
        Run(306, 676, "t"),
        Run(330, 683, "\x02", font="F2"),
        Run(345, 683, "u"),
        Run(370, 683, "(1.3)"),
    ]

    def test_one_column_equation_without_a_paragraph_above_stays_whole(self, parser, tmp_path):
        page = self._CENTRED + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert [b.content for b in _math(blocks)] == ["d/dt = ∂/∂t + u (1.3)"]

    def test_equation_on_a_page_without_paragraphs_stays_whole(self, parser, tmp_path):
        page = [*self._CENTRED, Run(72, 640, "A closing line."), Run(72, 626, "Another one.")]
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert [b.content for b in _math(blocks)] == ["d/dt = ∂/∂t + u (1.3)"]

    def test_number_column_with_minus_signs_stays_text(self, parser, tmp_path):
        column = [
            Run(160, 690, "\x06", font="F2"),
            Run(166, 690, "1.2"),
            Run(166, 676, "3.4"),
            Run(160, 662, "\x06", font="F2"),
            Run(166, 662, "5.6"),
        ]
        page = _PARA_ABOVE + column + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert not _math(blocks)
        assert "−5.6" in _block_containing(blocks, "3.4").content

    def test_truth_table_with_a_logic_header_stays_text(self, parser, tmp_path):
        header = [
            Run(160, 700, "A"),
            Run(220, 700, "B"),
            Run(280, 700, "A "),
            Run(290, 700, "\xd9", font="F5"),
            Run(297, 700, " B"),
        ]
        cells = [
            Run(160 + 60 * col, 676 - 24 * row, value)
            for row, values in enumerate(["TTT", "TFF", "FFF"])
            for col, value in enumerate(values)
        ]
        below = [Run(72, 600 - 14 * i, f"Below {_PARA_LINE}") for i in range(4)]
        page = _PARA_ABOVE + header + cells + below
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert not _math(blocks)

    def test_bounded_percentage_column_stays_text(self, parser, tmp_path):
        column = [
            run
            for i, (low, high) in enumerate([("5", "25%"), ("25", "50%"), ("50", "87%")])
            for run in [
                Run(160, 690 - 14 * i, f">{low} to "),
                Run(190, 690 - 14 * i, "\xa3", font="F5"),
                Run(196, 690 - 14 * i, high),
            ]
        ]
        page = _PARA_ABOVE + column + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert not _math(blocks)

    @pytest.mark.parametrize("relation", ["\xbb", "~"])
    def test_approximate_number_column_stays_text(self, parser, tmp_path, relation):
        # "78% ≈ 22" rows, with ≈ or ∼ set in the Symbol font.
        column = [
            run
            for i, (left, right) in enumerate([("78% ", "22"), ("21% ", "7"), ("1% ", "0.3")])
            for run in [
                Run(190 - 5 * len(left), 690 - 14 * i, left),
                Run(190, 690 - 14 * i, relation, font="F5"),
                Run(196, 690 - 14 * i, f" {right}"),
            ]
        ]
        page = _PARA_ABOVE + column + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert not _math(blocks)
        assert "78%" in _block_containing(blocks, "0.3").content

    def test_micro_unit_in_a_table_header_is_not_math(self, parser, tmp_path):
        header = [
            Run(160, 683, "SIZE ("),
            Run(187, 683, "\x08", font="F2"),
            Run(193, 683, "m) 0.1 "),
            Run(223, 683, "\x08", font="F2"),
            Run(229, 683, "m to 1"),
        ]
        page = _PARA_ABOVE + header + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert not _math(blocks)
        assert "μm" in _block_containing(blocks, "SIZE").content

    def test_one_relation_with_an_equation_number_is_math(self, parser, tmp_path):
        equation = [
            Run(160, 683, "dU "),
            Run(175, 683, "\xba", font="F5"),
            Run(182, 683, " dW/V"),
            Run(320, 683, "(2.17)"),
        ]
        page = _PARA_ABOVE + equation + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert [b.content for b in _math(blocks)] == ["dU ≡ dW/V (2.17)"]

    @pytest.mark.parametrize(
        ("before", "glyph", "after", "text"),
        [
            ("", "\xae", "", "→"),
            ("Client ", "\xae", " Server", "Client → Server"),
            ("3 ", "\xb4", " 4 Grid", "3 × 4 Grid"),
            ("Age ", "\xa3", " 5 Years", "Age ≤ 5 Years"),
            ("", "\x03", "-axis", "θ-axis"),
            ("", "\x03", "/s", "θ/s"),
        ],
    )
    def test_one_symbol_without_another_operator_stays_text(
        self, parser, tmp_path, before, glyph, after, text
    ):
        x = 160 + 4.5 * len(before)
        font = "F2" if glyph == "\x03" else "F5"
        line = [Run(160, 683, before), Run(x, 683, glyph, font=font), Run(x + 7, 683, after)]
        page = _PARA_ABOVE + [run for run in line if run.text] + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert not _math(blocks)
        assert text in "\n".join(b.content for b in blocks)

    def test_lone_symbol_box_stays_text(self, parser, tmp_path):
        page = _PARA_ABOVE + [Run(160, 683, "Kx "), Run(175, 683, "\x03", font="F2")] + _PARA_BELOW
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [page]))
        assert not _math(blocks)
