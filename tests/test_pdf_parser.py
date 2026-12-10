"""Tests for the PDF parser."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from mnemo.models import ContentType
from mnemo.parsing import parse_book
from mnemo.parsing.models import ContentBlock
from mnemo.pdf import PdfParser
from tests.fixtures.pdf_factory import (
    Code,
    Footnote,
    Heading,
    Item,
    LigatureLine,
    PageBreak,
    Para,
    Stamp,
    create_blank_pdf,
    create_cyclic_outline_pdf,
    create_landscape_pdf,
    create_ligature_pdf,
    create_named_dest_pdf,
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
