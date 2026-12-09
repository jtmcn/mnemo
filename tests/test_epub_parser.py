"""Tests for EPUB parser module."""

from __future__ import annotations

from pathlib import Path

import pytest
from bs4 import BeautifulSoup, Tag

from mnemo.chunking.chunker import Chunker
from mnemo.epub import EPUBParser
from mnemo.epub._classify import _is_math
from mnemo.epub._extract import _table_to_text
from mnemo.epub.content import _extract_math
from mnemo.epub.metadata import extract_metadata, normalize_isbn, normalize_isbn_lenient
from mnemo.models import Book, ContentType
from mnemo.parsing.models import ContentBlock
from tests.fixtures.epub_factory import (
    create_epub_from_toc,
    create_epub_with_code,
    create_epub_with_front_matter,
    create_epub_with_nested_toc,
    create_test_epub,
)


class TestNormalizeIsbn:
    """Tests for ISBN normalization with checksum validation."""

    def test_isbn13_with_hyphens(self) -> None:
        assert normalize_isbn("978-0-13-468599-1") == "9780134685991"

    def test_isbn10_valid(self) -> None:
        assert normalize_isbn("0-596-00712-4") == "0596007124"

    def test_isbn10_with_x(self) -> None:
        assert normalize_isbn("0-8044-2957-X") == "080442957X"

    def test_urn_format(self) -> None:
        assert normalize_isbn("urn:isbn:9780134685991") == "9780134685991"

    def test_invalid_isbn(self) -> None:
        assert normalize_isbn("not-an-isbn") is None

    def test_empty_isbn(self) -> None:
        assert normalize_isbn("") is None

    def test_bad_checksum_isbn13(self) -> None:
        """ISBN-13 with wrong check digit is rejected."""
        assert normalize_isbn("978-1-234-56789-0") is None

    def test_bad_checksum_isbn10(self) -> None:
        """ISBN-10 with wrong check digit is rejected."""
        assert normalize_isbn("0-13-468599-5") is None


class TestNormalizeIsbnLenient:
    """Tests for lenient ISBN normalization (format-only, no checksum)."""

    def test_accepts_valid_isbn13(self) -> None:
        assert normalize_isbn_lenient("978-0-13-468599-1") == "9780134685991"

    def test_accepts_bad_checksum_isbn13(self) -> None:
        """Lenient mode accepts format-valid ISBN with bad checksum."""
        assert normalize_isbn_lenient("978-1-234-56789-0") == "9781234567890"

    def test_accepts_isbn10_with_x(self) -> None:
        assert normalize_isbn_lenient("0-596-00712-X") == "059600712X"

    def test_rejects_invalid_format(self) -> None:
        assert normalize_isbn_lenient("not-an-isbn") is None

    def test_empty_isbn(self) -> None:
        assert normalize_isbn_lenient("") is None


class TestExtractMetadata:
    """Tests for metadata extraction."""

    def test_extracts_title_and_authors(self, tmp_path: Path) -> None:
        epub_path = create_test_epub(
            title="My Python Book",
            authors=["Alice Smith", "Bob Jones"],
            output_path=tmp_path / "test.epub",
        )

        book = extract_metadata(epub_path)

        assert book.title == "My Python Book"
        assert book.authors == ["Alice Smith", "Bob Jones"]
        assert len(book.id) == 6
        assert len(book.file_hash) == 64

    def test_extracts_isbn(self, tmp_path: Path) -> None:
        epub_path = create_test_epub(
            title="Book with ISBN",
            isbn="978-1-234-56789-0",
            output_path=tmp_path / "test.epub",
        )

        book = extract_metadata(epub_path)

        assert book.isbn == "9781234567890"

    def test_file_not_found(self) -> None:
        with pytest.raises(FileNotFoundError):
            extract_metadata(Path("/nonexistent/book.epub"))


class TestContentExtraction:
    """Tests for content type detection."""

    def test_detects_code_blocks(self, tmp_path: Path) -> None:
        epub_path = create_epub_with_code(output_path=tmp_path / "code_book.epub")
        parser = EPUBParser()

        book, blocks = parser.parse(epub_path)

        code_blocks = [b for b in blocks if b.content_type == ContentType.CODE]
        assert len(code_blocks) >= 1

        # Check language detection
        python_blocks = [b for b in code_blocks if b.language == "python"]
        assert len(python_blocks) >= 1

    def test_detects_tables(self, tmp_path: Path) -> None:
        epub_path = create_epub_with_code(output_path=tmp_path / "table_book.epub")
        parser = EPUBParser()

        book, blocks = parser.parse(epub_path)

        table_blocks = [b for b in blocks if b.content_type == ContentType.TABLE]
        assert len(table_blocks) >= 1

        # Check table format
        table = table_blocks[0]
        assert "|" in table.content
        assert "Structure" in table.content  # Header

    def test_detects_diagrams(self, tmp_path: Path) -> None:
        epub_path = create_epub_with_code(output_path=tmp_path / "diagram_book.epub")
        parser = EPUBParser()

        book, blocks = parser.parse(epub_path)

        diagram_blocks = [b for b in blocks if b.content_type == ContentType.DIAGRAM]
        assert len(diagram_blocks) >= 1

    def test_preserves_code_whitespace(self, tmp_path: Path) -> None:
        epub_path = create_epub_with_code(output_path=tmp_path / "ws_book.epub")
        parser = EPUBParser()

        book, blocks = parser.parse(epub_path)

        code_blocks = [b for b in blocks if b.content_type == ContentType.CODE]
        # Code blocks should preserve indentation
        python_code = next((b for b in code_blocks if "def " in b.content), None)
        assert python_code is not None
        assert "    " in python_code.content or "\t" in python_code.content


def _code_blocks(tmp_path: Path, body: str) -> list[ContentBlock]:
    epub = create_epub_from_toc(
        tmp_path / "b.epub", {"ch1.xhtml": body}, [("Chapter 1", "ch1.xhtml", [])]
    )
    _, blocks = EPUBParser().parse(epub)
    return [b for b in blocks if b.content_type == ContentType.CODE]


class TestTokenizedCodeBlocks:
    """O'Reilly EPUBs wrap each highlighted token in its own <code> inside the <pre>."""

    TOKENIZED = (
        "<h1>Chapter 1</h1><p>Intro.</p>"
        '<pre data-code-language="python" data-type="programlisting">\n'
        '<code class="k">def</code> <code class="nf">lag</code><code class="p">(</code>'
        '<code class="bp">self</code><code class="p">):</code>\n'
        ' <code class="k">return</code> <code class="n">offsets_lag</code>\n'
        "</pre><p>Outro.</p>"
    )

    def test_tokenized_code_keeps_lines_and_indentation(self, tmp_path: Path) -> None:
        code_blocks = _code_blocks(tmp_path, self.TOKENIZED)
        assert [b.content for b in code_blocks] == ["def lag(self):\n return offsets_lag"]
        assert code_blocks[0].language == "python"

    def test_single_code_wrapper_unchanged(self, tmp_path: Path) -> None:
        body = (
            "<h1>Chapter 1</h1>"
            '<pre>\n<code class="language-python">    x = 1\ny = 2\n</code>\n</pre>'
        )
        assert [b.content for b in _code_blocks(tmp_path, body)] == ["    x = 1\ny = 2"]

    def test_standalone_code_block_unchanged(self, tmp_path: Path) -> None:
        body = "<h1>Chapter 1</h1><code>a = 1\nb = 2</code>"
        assert [b.content for b in _code_blocks(tmp_path, body)] == ["a = 1\nb = 2"]

    def test_pre_without_code_keeps_text(self, tmp_path: Path) -> None:
        body = '<h1>Chapter 1</h1><pre class="programlisting">\n  a = 1\nb = 2\n</pre>'
        assert [b.content for b in _code_blocks(tmp_path, body)] == ["  a = 1\nb = 2"]

    def test_tokenized_listing_becomes_its_own_code_chunk(self, tmp_path: Path) -> None:
        listing = (
            "def lag(self):\n"
            " processed = self.read_processed()\n"
            " available = self.read_available()\n"
            " return {p: o - processed[p] for p, o in available.items()}"
        )
        # One <code> per word, as O'Reilly's highlighter emits.
        tokenized = "\n".join(
            " ".join(f"<code>{w}</code>" for w in line.split(" ")) for line in listing.split("\n")
        )
        body = (
            "<h1>Chapter 1</h1><p>The lag function compares offsets.</p>"
            f'<pre data-code-language="python">\n{tokenized}\n</pre>'
            "<p>That was only a snippet.</p>"
        )
        blocks = EPUBParser().parse(
            create_epub_from_toc(
                tmp_path / "b.epub", {"ch1.xhtml": body}, [("Chapter 1", "ch1.xhtml", [])]
            )
        )[1]

        chunks = Chunker().chunk("book01", blocks)

        code_chunks = [c for c in chunks if c.content_type == ContentType.CODE]
        assert len(code_chunks) == 1
        assert code_chunks[0].content.endswith(listing)


class TestWordBoundaryFix:
    """Tests for PARSE-01: word boundary preservation across inline elements."""

    def test_word_boundaries_preserved_across_inline_elements(self, tmp_path: Path) -> None:
        epub_path = create_test_epub(
            title="Word Boundary Test",
            authors=["Test Author"],
            chapters=[
                {
                    "title": "Chapter 1",
                    "content": "<p><span>a</span><span>strategy</span> for <em>success</em></p>",
                }
            ],
            output_path=tmp_path / "word_boundary.epub",
        )
        parser = EPUBParser()

        _, blocks = parser.parse(epub_path)

        text_blocks = [b for b in blocks if b.content_type == ContentType.TEXT]
        all_text = " ".join(b.content for b in text_blocks)
        assert "astrategy" not in all_text
        assert "a strategy" in all_text

    def test_inline_sibling_word_boundaries(self, tmp_path: Path) -> None:
        epub_path = create_test_epub(
            title="Sibling Boundary Test",
            authors=["Test Author"],
            chapters=[
                {
                    "title": "Chapter 1",
                    "content": "<p><em>bold</em><strong>text</strong> here</p>",
                }
            ],
            output_path=tmp_path / "sibling_boundary.epub",
        )
        parser = EPUBParser()

        _, blocks = parser.parse(epub_path)

        text_blocks = [b for b in blocks if b.content_type == ContentType.TEXT]
        all_text = " ".join(b.content for b in text_blocks)
        assert "boldtext" not in all_text
        assert "bold text" in all_text


class TestTableCellSpacing:
    def _table(self, tmp_path: Path, cell: str) -> str:
        body = f"<table><tr><th>Cost</th></tr><tr><td>{cell}</td></tr></table>"
        epub = create_epub_from_toc(
            tmp_path / "t.epub", {"ch1.xhtml": body}, [("Ch 1", "ch1.xhtml", [])]
        )
        blocks = EPUBParser().parse(epub)[1]
        return next(b.content for b in blocks if b.content_type == ContentType.TABLE)

    def test_spaces_between_spans_kept(self, tmp_path: Path) -> None:
        cell = "<span>O(n) </span>time, <span>O(1) </span>space"
        assert "| O(n) time, O(1) space |" in self._table(tmp_path, cell)

    def test_code_spans_in_cell_not_spaced(self) -> None:
        # Unit level: the EPUB fixture pretty-prints, adding whitespace between spans.
        cell = "<span>Schedule</span><span>::</span><span>builder</span><span>()</span>"
        table = _make_tag(f"<table><tr><td>{cell}</td></tr></table>")
        assert _table_to_text(table) == "| Schedule::builder() |\n| ------------------- |"

    def test_line_break_in_cell_is_a_space(self) -> None:
        table = _make_tag("<table><tr><td>Line one<br/>Line two</td></tr></table>")
        assert _table_to_text(table).startswith("| Line one Line two |")

    def test_paragraphs_in_cell_are_spaced(self) -> None:
        table = _make_tag("<table><tr><td><p>Para</p><p>Two</p></td></tr></table>")
        assert _table_to_text(table).startswith("| Para Two |")


class TestSemicolonAuthorSplit:
    """Tests for PARSE-02: semicolon-delimited author splitting."""

    def test_semicolon_delimited_authors(self, tmp_path: Path) -> None:
        epub_path = create_test_epub(
            title="Multi Author Book",
            raw_creators=["Smith, Alice; Jones, Bob;"],
            output_path=tmp_path / "multi_author.epub",
        )

        book = extract_metadata(epub_path)

        assert book.authors == ["Smith, Alice", "Jones, Bob"]

    def test_author_trailing_semicolon(self, tmp_path: Path) -> None:
        epub_path = create_test_epub(
            title="Single Author Book",
            raw_creators=["Alice Smith;"],
            output_path=tmp_path / "single_author.epub",
        )

        book = extract_metadata(epub_path)

        assert book.authors == ["Alice Smith"]


class TestFrontMatterLabels:
    """Tests for PARSE-03: front-matter section label inference."""

    def test_front_matter_cover_label(self, tmp_path: Path) -> None:
        epub_path = create_epub_with_front_matter(
            front_matter_items=[{"filename": "cover.xhtml", "content": "<p>Cover page</p>"}],
            output_path=tmp_path / "cover_fm.epub",
        )
        parser = EPUBParser()

        _, blocks = parser.parse(epub_path)

        cover_blocks = [b for b in blocks if "cover.xhtml" in b.source_file]
        assert len(cover_blocks) > 0, "Expected blocks from cover.xhtml"
        for block in cover_blocks:
            assert block.section_path == ["Cover"], f"Expected ['Cover'], got {block.section_path}"

    def test_front_matter_toc_label(self, tmp_path: Path) -> None:
        epub_path = create_epub_with_front_matter(
            front_matter_items=[{"filename": "toc.xhtml", "content": "<p>Table of Contents</p>"}],
            output_path=tmp_path / "toc_fm.epub",
        )
        parser = EPUBParser()

        _, blocks = parser.parse(epub_path)

        toc_blocks = [b for b in blocks if "toc.xhtml" in b.source_file]
        assert len(toc_blocks) > 0, "Expected blocks from toc.xhtml"
        for block in toc_blocks:
            assert block.section_path == ["Table of Contents"], (
                f"Expected ['Table of Contents'], got {block.section_path}"
            )

    def test_unknown_href_gets_filename_label(self, tmp_path: Path) -> None:
        """Unknown filenames get a title-cased filename stem as fallback section label."""
        epub_path = create_epub_with_front_matter(
            front_matter_items=[
                {"filename": "random_file.xhtml", "content": "<p>Unknown content</p>"}
            ],
            output_path=tmp_path / "unknown_fm.epub",
        )
        parser = EPUBParser()

        _, blocks = parser.parse(epub_path)

        unknown_blocks = [b for b in blocks if "random_file.xhtml" in b.source_file]
        assert len(unknown_blocks) > 0, "Expected blocks from random_file.xhtml"
        for block in unknown_blocks:
            assert block.section_path == ["Random File"], (
                f"Expected ['Random File'], got {block.section_path}"
            )

    def test_front_matter_prefix_match(self, tmp_path: Path) -> None:
        epub_path = create_epub_with_front_matter(
            front_matter_items=[
                {"filename": "preface_01.xhtml", "content": "<p>Preface content</p>"}
            ],
            output_path=tmp_path / "preface_fm.epub",
        )
        parser = EPUBParser()

        _, blocks = parser.parse(epub_path)

        preface_blocks = [b for b in blocks if "preface_01.xhtml" in b.source_file]
        assert len(preface_blocks) > 0, "Expected blocks from preface_01.xhtml"
        for block in preface_blocks:
            assert block.section_path == ["Preface"], (
                f"Expected ['Preface'], got {block.section_path}"
            )


class TestTocParsing:
    """Tests for TOC parsing and section hierarchy."""

    def test_extracts_section_paths(self, tmp_path: Path) -> None:
        epub_path = create_test_epub(
            title="Structured Book",
            chapters=[
                {"title": "Introduction", "content": "<p>Intro text</p>"},
                {"title": "Chapter 1", "content": "<p>Main content</p>"},
            ],
            output_path=tmp_path / "toc_book.epub",
        )
        parser = EPUBParser()

        book, blocks = parser.parse(epub_path)

        # Check that section paths are populated
        section_paths = [b.section_path for b in blocks if b.section_path]
        assert len(section_paths) > 0

    @pytest.mark.parametrize("ncx_only", [False, True])
    def test_nested_toc_paths_keep_every_ancestor(self, tmp_path: Path, ncx_only: bool) -> None:
        epub_path = create_epub_with_nested_toc(tmp_path / "nested.epub", ncx_only=ncx_only)

        _, blocks = EPUBParser().parse(epub_path)

        part, chapter = "III: Knowledge Graph Completion", "8. Instance Matching"
        paths = {b.content: b.section_path for b in blocks}
        assert paths["Part overview text."] == [part]
        assert paths["Chapter overview text."] == [part, chapter]
        assert paths["Introduction text."] == [part, chapter, "8.1. Introduction"]
        assert paths["Pipeline text."] == [part, chapter, "8.4. Two Step Pipeline"]
        blocking = [part, chapter, "8.4. Two Step Pipeline", "8.4.1. Blocking"]
        assert paths["Blocking text."] == blocking
        assert paths["Sliding window text."] == [*blocking, "Sliding windows"]
        assert paths["Exercise text."] == [part, chapter, "8.13. Exercises"]

    def test_title_heading_after_a_chapter_number_paragraph_is_not_a_subsection(
        self, tmp_path: Path
    ) -> None:
        epub_path = create_test_epub(
            chapters=[
                {
                    "title": "3. Best Practices",
                    "heading": "",
                    "content": '<p class="chapnum">3</p><h1>Best Practices</h1><p>Body.</p>',
                }
            ],
            output_path=tmp_path / "chapnum.epub",
        )

        _, blocks = EPUBParser().parse(epub_path)

        assert {b.content: b.section_path for b in blocks}["Body."] == ["3. Best Practices"]

    def _paths(self, tmp_path: Path, files: dict[str, str], toc: list) -> dict[str, list[str]]:
        _, blocks = EPUBParser().parse(create_epub_from_toc(tmp_path / "b.epub", files, toc))
        return {b.content: b.section_path for b in blocks}

    def test_toc_title_whitespace_is_collapsed(self, tmp_path: Path) -> None:
        files = {"ch1.xhtml": '<h1>Ch 1</h1><p>Intro.</p><h2><a id="s1"/>1.1</h2><p>Body.</p>'}
        toc = [("Ch 1", "ch1.xhtml", [("1.1 Two\n  Lines", "ch1.xhtml#s1", [])])]

        assert self._paths(tmp_path, files, toc)["Body."] == ["Ch 1", "1.1 Two Lines"]

    def test_anchor_in_a_docbook_titlepage_wrapper_starts_its_section(self, tmp_path: Path) -> None:
        sect = (
            '<div class="sect1"><div class="titlepage"><div><div><h2><a id="{id}"/>{t}</h2>'
            "</div></div></div><p>{body}</p></div>"
        )
        files = {
            "ch1.xhtml": '<div class="chapter"><div class="titlepage"><h1>Chapter 1. Basics</h1>'
            "</div><p>Intro body.</p>"
            + sect.format(id="s11", t="1.1 First", body="First body.")
            + sect.format(id="s12", t="1.2 Second", body="Second body.")
            + "</div>"
        }
        toc = [
            (
                "Chapter 1. Basics",
                "ch1.xhtml",
                [("1.1 First", "ch1.xhtml#s11", []), ("1.2 Second", "ch1.xhtml#s12", [])],
            )
        ]

        paths = self._paths(tmp_path, files, toc)

        chapter = "Chapter 1. Basics"
        assert paths["Intro body."] == [chapter]
        assert paths["First body."] == [chapter, "1.1 First"]
        assert paths["Second body."] == [chapter, "1.2 Second"]

    def test_heading_alone_in_a_div_labels_what_follows(self, tmp_path: Path) -> None:
        files = {
            "ch1.xhtml": '<h1>Chapter 1</h1><p>Intro.</p><div class="h"><h2>1.1 First</h2></div>'
            "<p>First body.</p>"
        }

        paths = self._paths(tmp_path, files, [("Chapter 1", "ch1.xhtml", [])])

        assert paths["First body."] == ["Chapter 1", "1.1 First"]

    def test_file_opening_on_a_subsection_heading_keeps_its_chapter(self, tmp_path: Path) -> None:
        files = {
            "ch5.xhtml": '<img src="t.png" alt=""/><h2>Introduction</h2><p>Intro body.</p>'
            "<h2>5.2 Details</h2><p>Details body.</p>"
        }

        paths = self._paths(tmp_path, files, [("Chapter 5: Foo", "ch5.xhtml", [])])

        assert paths["Intro body."] == ["Chapter 5: Foo", "Introduction"]
        assert paths["Details body."] == ["Chapter 5: Foo", "5.2 Details"]

    def test_chapter_title_spelled_unlike_its_entry_is_not_a_subsection(
        self, tmp_path: Path
    ) -> None:
        files = {
            "ch1.xhtml": "<h1>Chapter 1 - Getting Started</h1><p>Body.</p>"
            "<h1>Summary</h1><p>Sum body.</p>"
        }

        paths = self._paths(tmp_path, files, [("1 Getting Started", "ch1.xhtml", [])])

        assert paths["Body."] == ["1 Getting Started"]

    def test_untocd_heading_after_an_anchored_section_is_its_sibling(self, tmp_path: Path) -> None:
        files = {
            "ch8.xhtml": "<h1>Chapter 8 Matching</h1><p>Ch body.</p>"
            '<a id="s84"></a><h2>8.4 Two-Step Pipeline</h2><p>Pipe body.</p>'
            "<h3>Blocking</h3><p>Block body.</p><h2>8.5 Untocd</h2><p>Untoc body.</p>"
        }
        toc = [("8. Matching", "ch8.xhtml", [("8.4. Two Step Pipeline", "ch8.xhtml#s84", [])])]

        paths = self._paths(tmp_path, files, toc)

        pipeline = ["8. Matching", "8.4. Two Step Pipeline"]
        assert paths["Pipe body."] == pipeline
        assert paths["Block body."] == [*pipeline, "Blocking"]
        assert paths["Untoc body."] == ["8. Matching", "8.5 Untocd"]

    def test_list_of_figures_entry_does_not_relabel_its_chapter(self, tmp_path: Path) -> None:
        files = {
            "ch1.xhtml": '<h1>Ch 1</h1><p>Intro.</p><p id="fig1">Figure 1.1 A thing</p>'
            "<h2>1.1 Sec</h2><p>Sec body.</p>",
            "lof.xhtml": "<h1>List of Figures</h1><p>Figures.</p>",
        }
        toc = [
            ("Ch 1", "ch1.xhtml", []),
            ("List of Figures", "lof.xhtml", [("Figure 1.1 A thing", "ch1.xhtml#fig1", [])]),
        ]

        paths = self._paths(tmp_path, files, toc)

        assert paths["Sec body."] == ["Ch 1", "1.1 Sec"]

    def test_single_file_chapters_listed_beside_its_own_entry_keep_their_anchors(
        self, tmp_path: Path
    ) -> None:
        files = {
            "book.xhtml": '<h1>Start</h1><p>Start body.</p><h1 id="c1">Chapter One</h1>'
            '<p>One body.</p><h2 id="c11">1.1 Sub</h2><p>Sub body.</p>'
        }
        toc = [
            ("Start", "book.xhtml", []),
            ("Chapter One", "book.xhtml#c1", [("1.1 Sub", "book.xhtml#c11", [])]),
        ]

        paths = self._paths(tmp_path, files, toc)

        assert paths["One body."] == ["Chapter One"]
        assert paths["Sub body."] == ["Chapter One", "1.1 Sub"]

    def test_part_pointing_at_its_first_chapter_file_keeps_the_chapter(
        self, tmp_path: Path
    ) -> None:
        files = {
            "ch1.xhtml": "<h1>Chapter 1 Basics</h1><p>One body.</p>",
            "ch2.xhtml": "<h1>Chapter 2 More</h1><p>Two body.</p>",
        }
        toc = [
            (
                "Part I",
                "ch1.xhtml",
                [("Chapter 1 Basics", "ch1.xhtml", []), ("Chapter 2 More", "ch2.xhtml", [])],
            )
        ]

        paths = self._paths(tmp_path, files, toc)

        assert paths["One body."] == ["Part I", "Chapter 1 Basics"]
        assert paths["Two body."] == ["Part I", "Chapter 2 More"]

    def test_part_page_before_its_chapter_in_one_file_adds_no_duplicate_level(
        self, tmp_path: Path
    ) -> None:
        files = {
            "ch1.xhtml": "<h1>Part I</h1><p>Part intro.</p><h1>Chapter 1 Basics</h1>"
            "<p>One body.</p><h2>1.1 First</h2><p>First body.</p>"
        }
        toc = [("Part I", "ch1.xhtml", [("Chapter 1 Basics", "ch1.xhtml", [])])]

        paths = self._paths(tmp_path, files, toc)

        assert paths["One body."] == ["Part I", "Chapter 1 Basics"]
        assert paths["First body."] == ["Part I", "Chapter 1 Basics", "1.1 First"]

    def test_heading_after_body_text_starts_a_sibling_section(self, tmp_path: Path) -> None:
        epub_path = create_test_epub(
            chapters=[
                {
                    "title": "Chapter 1",
                    "content": "<p>Opening text.</p><h1>Chapter 2</h1><p>Second text.</p>",
                }
            ],
            output_path=tmp_path / "two_chapters_one_file.epub",
        )

        _, blocks = EPUBParser().parse(epub_path)

        paths = {b.content: b.section_path for b in blocks}
        assert paths["Opening text."] == ["Chapter 1"]
        assert paths["Second text."] == ["Chapter 2"]

    def test_truncated_toc_label_takes_its_heading(self, tmp_path: Path) -> None:
        files = {
            "ch1.xhtml": "<h1>Ch 1</h1><p>Intro.</p>"
            '<h2><a id="p1"/>Optical Sonics, Part 1</h2><p>One body.</p>'
            '<h2><a id="p2"/>Optical Sonics, Part 2</h2><p>Two body.</p>'
        }
        toc = [
            (
                "Ch 1",
                "ch1.xhtml",
                [
                    ("Optical Sonics, Part", "ch1.xhtml#p1", []),
                    ("Optical Sonics, Part", "ch1.xhtml#p2", []),
                ],
            )
        ]

        paths = self._paths(tmp_path, files, toc)

        assert paths["One body."] == ["Ch 1", "Optical Sonics, Part 1"]
        assert paths["Two body."] == ["Ch 1", "Optical Sonics, Part 2"]

    def test_page_number_glued_to_toc_label_is_dropped(self, tmp_path: Path) -> None:
        files = {
            "ch2.xhtml": '<h2 id="ch2">2<br/>Acoustics Basics</h2><p>Ch body.</p>'
            '<h3><a id="s1"/>Filters</h3><p>Filter body.</p>'
        }
        toc = [("2 Acoustics Basics130", "ch2.xhtml#ch2", [("Filters", "ch2.xhtml#s1", [])])]

        paths = self._paths(tmp_path, files, toc)

        assert paths["Ch body."] == ["2 Acoustics Basics"]
        assert paths["Filter body."] == ["2 Acoustics Basics", "Filters"]

    def test_corrected_toc_label_reaches_children_in_a_later_file(self, tmp_path: Path) -> None:
        files = {
            "ch2.xhtml": '<h2 id="ch2">2 Acoustics Basics</h2><p>Ch body.</p>',
            "ch2b.xhtml": "<h3>Filters</h3><p>Filter body.</p>",
        }
        toc = [("2 Acoustics Basics130", "ch2.xhtml#ch2", [("Filters", "ch2b.xhtml", [])])]

        paths = self._paths(tmp_path, files, toc)

        assert paths["Filter body."] == ["2 Acoustics Basics", "Filters"]

    def test_page_number_glued_to_unanchored_toc_label_is_dropped(self, tmp_path: Path) -> None:
        files = {"ch2.xhtml": "<h2>2 Acoustics Basics</h2><p>Ch body.</p>"}
        toc = [("2 Acoustics Basics130", "ch2.xhtml", [])]

        assert self._paths(tmp_path, files, toc)["Ch body."] == ["2 Acoustics Basics"]

    def test_untocd_file_without_heading_continues_previous_section(self, tmp_path: Path) -> None:
        files = {
            "index.xhtml": '<h2 id="index">Index</h2><p>Aardvark, 1</p>',
            "index1.xhtml": "<p>Zebra, 9</p>",
        }
        toc = [("Index", "index.xhtml#index", [])]

        paths = self._paths(tmp_path, files, toc)

        assert paths["Zebra, 9"] == ["Index"]


class TestEPUBParser:
    """Tests for main EPUBParser class."""

    def test_parse_returns_book_and_blocks(self, tmp_path: Path) -> None:
        epub_path = create_test_epub(
            title="Test Book",
            authors=["Test Author"],
            output_path=tmp_path / "parser_test.epub",
        )
        parser = EPUBParser()

        result = parser.parse(epub_path)

        assert isinstance(result, tuple)
        assert len(result) == 2

        book, blocks = result
        assert isinstance(book, Book)
        assert isinstance(blocks, list)
        assert all(isinstance(b, ContentBlock) for b in blocks)

    def test_book_has_structure_source(self, tmp_path: Path) -> None:
        epub_path = create_test_epub(
            title="Structure Test",
            output_path=tmp_path / "structure.epub",
        )
        parser = EPUBParser()

        book, _ = parser.parse(epub_path)

        assert book.structure_source in ("toc", "inferred")

    def test_file_not_found_error(self) -> None:
        parser = EPUBParser()

        with pytest.raises(FileNotFoundError):
            parser.parse(Path("/nonexistent/book.epub"))

    def test_parser_import(self) -> None:
        """Verify parser can be imported from package."""
        from mnemo.epub import EPUBParser

        assert EPUBParser is not None


# ============================================================================
# Math Extraction Tests
# ============================================================================


def _make_tag(html: str) -> Tag:
    """Parse HTML fragment and return the first tag."""
    soup = BeautifulSoup(html, "html.parser")
    return next(soup.children)


class TestIsMathHeuristic:
    """The LaTeX text heuristic must not swallow code.

    "$x$" also matches PHP and shell variables. On a container element one
    such pair classified an entire chapter as math, and math blocks are never
    split — a real book produced 9,653-token chunks that no provider accepts.
    """

    def test_php_variables_are_not_math(self) -> None:
        tag = _make_tag(
            "<div><p>Intro prose.</p>"
            "<pre><code>$flag = true;\nwhile ($flag) { $flag = false; }</code></pre></div>"
        )
        assert _is_math(tag) is False

    def test_shell_variables_on_one_line_are_not_math(self) -> None:
        tag = _make_tag("<div><pre><code>echo $HOME and $PATH</code></pre></div>")
        assert _is_math(tag) is False

    def test_inline_latex_still_detected(self) -> None:
        tag = _make_tag("<p>The value $x^2 + y^2$ is constant.</p>")
        assert _is_math(tag) is True

    def test_mathml_still_detected(self) -> None:
        assert _is_math(_make_tag("<math><mrow><mi>x</mi></mrow></math>")) is True

    def test_math_class_still_detected(self) -> None:
        assert _is_math(_make_tag('<div class="equation">anything</div>')) is True

    def test_dollar_pair_across_paragraphs_is_not_math(self) -> None:
        """A container is never a math node, whatever dollar signs it holds."""
        tag = _make_tag("<div><p>cost $5 for one</p><p>and $7 for two</p></div>")
        assert _is_math(tag) is False

    def test_prose_chapter_with_dollar_amounts_is_not_math(self) -> None:
        """Prices in prose used to make a whole chapter one atomic MATH block.

        No code involved, so the pre/code guard alone did not catch it — the
        element being a container is what makes it untrustworthy.
        """
        tag = _make_tag(
            '<div class="chapter"><p>Intro.</p>'
            "<p>Plans ranged from $5 to $10 per month.</p><p>More.</p></div>"
        )
        assert _is_math(tag) is False

    @pytest.mark.parametrize(
        "html",
        [
            '<div class="programlisting">echo $HOME and $PATH</div>',
            '<div class="listing"><span>$a = 1; $b = 2;</span></div>',
            '<p class="code">export $FOO=$BAR</p>',
        ],
    )
    def test_class_marked_code_is_not_math(self, html: str) -> None:
        """Publishers mark code with a class on non-pre elements.

        _is_code_block only inspects pre/code tags, so these would otherwise
        fall through to the math path.
        """
        assert _is_math(_make_tag(html)) is False

    def test_inline_latex_with_markup_still_detected(self) -> None:
        """Subscripts inside the delimiters must not break detection."""
        tag = _make_tag("<p>where $a<sub>i</sub> + b$ holds.</p>")
        assert _is_math(tag) is True


class TestExtractMath:
    """Tests for _extract_math function."""

    def test_wrapper_with_math_element(self) -> None:
        """Div wrapping a <math> element returns the <math> markup."""
        tag = _make_tag('<div class="math"><math><mrow><mi>x</mi></mrow></math></div>')
        result = _extract_math(tag)
        assert result == "<math><mrow><mi>x</mi></mrow></math>"

    def test_bare_mathml_elements_return_raw_markup(self) -> None:
        """Span with bare MathML elements returns raw markup, not spaced text."""
        tag = _make_tag('<span class="math"><mi>d</mi><mi>o</mi><mi>t</mi></span>')
        result = _extract_math(tag)
        # Should preserve markup, not produce "d o t"
        assert "<mi>" in result
        assert "d o t" not in result

    def test_latex_math_no_extra_spaces(self) -> None:
        """Plain LaTeX text is concatenated without extra spaces."""
        tag = _make_tag('<span class="math">$x^2$</span>')
        result = _extract_math(tag)
        assert result == "$x^2$"

    def test_math_root_element(self) -> None:
        """A <math> element itself returns raw markup."""
        tag = _make_tag("<math><mi>y</mi></math>")
        result = _extract_math(tag)
        assert result == "<math><mi>y</mi></math>"


class TestClassAttributeOrdering:
    """Language detection must not depend on the process hash seed.

    _classes() returns a list, not a set: _detect_code_language returns the
    first language-bearing class it sees, so set iteration order would make
    the same EPUB yield different `language` metadata run to run.
    """

    def test_classes_preserves_document_order(self):
        from bs4 import BeautifulSoup

        from mnemo.epub._classify import _classes

        el = BeautifulSoup('<pre class="alpha beta gamma">x</pre>', "html.parser").find("pre")
        assert _classes(el) == ["alpha", "beta", "gamma"]

    def test_first_language_class_wins(self):
        from bs4 import BeautifulSoup

        from mnemo.epub._classify import _detect_code_language

        el = BeautifulSoup('<pre class="python language-ruby">x</pre>', "html.parser").find("pre")
        assert _detect_code_language(el) == "python"

    def test_string_valued_class_is_not_split_into_characters(self):
        """bs4 types `class` as str | list[str]; the str case must stay whole."""
        from unittest.mock import MagicMock

        from mnemo.epub._classify import _classes

        tag = MagicMock()
        tag.get.return_value = "python"
        assert _classes(tag) == ["python"]
