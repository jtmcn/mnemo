"""PDF parser for Mnemo using pdfminer.six."""

from __future__ import annotations

import hashlib
import logging
import math
import re
import statistics
from bisect import bisect_right
from collections import Counter, deque
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pdfminer.layout import LAParams, LTChar, LTPage, LTTextBox, LTTextLine
from pdfminer.pdfdocument import (
    PDFDestinationNotFound,
    PDFDocument,
    PDFNoOutlines,
    PDFPasswordIncorrect,
)
from pdfminer.pdfinterp import PDFPageInterpreter
from pdfminer.pdfpage import PDFPage
from pdfminer.pdfparser import PDFParser
from pdfminer.pdftypes import resolve1
from pdfminer.psparser import PSLiteral
from pdfminer.utils import decode_text

from mnemo.models import Book, ContentType, is_boilerplate_section
from mnemo.parsing.models import ContentBlock
from mnemo.parsing.text import expand_ligatures, is_monospace_font, split_authors
from mnemo.pdf.equations import (
    Span,
    column_of,
    in_span,
    is_display_box,
    is_math_region,
    render_region,
)
from mnemo.pdf.glyphs import GlyphAwareAggregator, GlyphNameResourceManager
from mnemo.pdf.headings import (
    bookmark_chapter,
    chapter_number,
    display_title,
    is_machine_made,
    is_section_bookmark,
    numbered_heading,
    shared_prefix,
)

logger = logging.getLogger(__name__)

# A word broken across lines has lowercase on both sides of the hyphen; capitals or
# digits ("LLM-\ndriven", "2023-\n2025") mark a real compound and are kept.
_SOFT_HYPHEN_BREAK = re.compile(r"(?<=[a-z])-\n(?=[a-z])")
_KEPT_HYPHEN_BREAK = re.compile(r"(?<=\S)-\n")
_WHITESPACE = re.compile(r"\s+")
_PAGE_NUMBER_TOKEN = re.compile(r"\b(?:\d+|[ivx]+)\b", re.IGNORECASE)
_PAGE_NUMBER = re.compile(r"\d{1,4}|[ivx]{1,7}", re.IGNORECASE)
_DIGITS = re.compile(r"\d+")
# A run-in subhead label ("a. First case") that starts body text, not a title's next line.
_LETTERED = re.compile(r"[a-z]\.\s")

# Running headers, footers and watermarks sit in the outer tenth of the page and
# recur within a few pages with only the page number changing. Comparing nearby
# pages only also keeps memory flat: a page is emitted once its neighbours are laid out.
_MARGIN_FRACTION = 0.1
_FURNITURE_WINDOW = 3
# A slug recurs on most pages; code lines alike at the foot of three pages are code.
_MONO_RECURRENCE = 3
# Keys hold no whitespace, so this prefix keeps monospace keys apart from all others.
_MONO_KEY = "mono "
# A slug ending "Page 41" can sit in a 2-page typesetter file, so one other page is enough.
_SLUG_TAIL = re.compile(r"\bPage\s+(?:\d+|[ivx]+)\s*$", re.IGNORECASE)

# pdfminer's default 0.5 splits books set at ~1.6x leading into one box per line;
# paragraph and heading gaps stay well above 0.8.
_LINE_MARGIN = 0.8
# A top-level entry set this much smaller than the chapter headings is a section.
_SECTION_SIZE_RATIO = 0.75
# An entry's heading is the largest of its first few boxes (a "CHAPTER 2" label sits above it).
_HEADING_BOXES = 3
# A heading's glyphs at most this fraction of its title's size, raised, are a footnote marker;
# lowered ones are subscripts ("CO2").
_MARKER_SIZE_RATIO = 0.8
_MARKER_RISE = 0.15
# A line this much larger than the page's body text can be a numbered section heading.
_SECTION_HEADING_RATIO = 1.15
_CHAPTER_PREFIX = re.compile(r"^(?:chapter|part)\s+\w+\s*[.:\-\u2013\u2014]?\s*")

# Some fonts follow a ligature with a space glyph drawn over the next letter: measured
# gaps run ~0.15 of the space's width, against ~1.0 for a real word space.
_LIGATURE_SPACE_GAP = 0.5
_LIGATURE_CHARS = frozenset("\ufb00\ufb01\ufb02\ufb03\ufb04\ufb05\ufb06")

# (page index, negated y) so that ascending order is reading order.
_Position = tuple[int, float]

# Index of the "top" operand in an explicit destination, by fit type.
_TOP_OPERAND: dict[str | bytes, int] = {"XYZ": 3, "FitH": 2, "FitBH": 2}


class PdfParser:
    """Parser for born-digital PDFs via pdfminer.six.

    Sections come from the bookmark outline; a PDF without a readable one
    yields unsectioned blocks. There is no OCR, so a scan without a text
    layer is rejected.
    """

    SUPPORTED_EXTENSIONS = {".pdf"}

    def parse(self, file_path: Path | str) -> tuple[Book, list[ContentBlock]]:
        """Parse a PDF file into Book metadata and ContentBlocks.

        Raises:
            FileNotFoundError: If file doesn't exist
            ValueError: If the PDF is password-protected or has no extractable text
        """
        file_path = Path(file_path)
        if not file_path.exists():
            raise FileNotFoundError(f"PDF file not found: {file_path}")

        file_bytes = file_path.read_bytes()

        # pdfminer reads objects lazily, so everything that touches doc stays in here.
        with file_path.open("rb") as f:
            try:
                doc = PDFDocument(PDFParser(f))
            except PDFPasswordIncorrect as e:
                raise ValueError(f"{file_path.name} is password-protected") from e
            pages = list(PDFPage.create_pages(doc))
            outline = self._resolve_outline(doc, {page.pageid: i for i, page in enumerate(pages)})
            blocks = self._extract_content(pages, outline)
            title = self._info_field(doc, "Title") or file_path.stem
            authors = split_authors(self._info_field(doc, "Author"))

        if not blocks:
            raise ValueError(f"{file_path.name} has no extractable text (a scan without OCR?)")

        book = Book(
            id=Book.generate_id(file_bytes, title, authors[0] if authors else None),
            title=title,
            authors=authors,
            file_hash=hashlib.sha256(file_bytes).hexdigest(),
            structure_source="toc" if outline else "inferred",
        )
        return book, blocks

    @staticmethod
    def _info_field(doc: PDFDocument, key: str) -> str:
        """First non-empty value for key across the document info dicts."""
        for info in doc.info:
            value = resolve1(info.get(key))
            text = decode_text(value) if isinstance(value, bytes) else value
            if isinstance(text, str) and text.strip():
                return text.strip()
        return ""

    def _resolve_outline(
        self, doc: PDFDocument, page_index: dict[object, int]
    ) -> list[tuple[_Position, list[str]]]:
        """Bookmarks as (position, section path), sorted into reading order."""
        try:
            raw = list(doc.get_outlines())
        except PDFNoOutlines:
            return []
        except Exception as e:
            # pdfminer recurses per sibling, so a cyclic or ~1000-long /Next chain
            # raises RecursionError; losing sections beats losing the book.
            logger.warning("Ignoring unreadable PDF outline (%s: %s)", type(e).__name__, e)
            return []

        entries: list[tuple[_Position, list[str]]] = []
        stack: list[str] = []
        for level, title, dest, action, _ in raw:
            del stack[level - 1 :]
            stack.append(expand_ligatures(str(title).strip()))
            position = self._destination_position(doc, dest, action, page_index)
            if position is not None:
                entries.append((position, list(stack)))

        entries.sort(key=lambda entry: entry[0])
        return entries

    @staticmethod
    def _destination_position(
        doc: PDFDocument, dest: Any, action: Any, page_index: dict[object, int]
    ) -> _Position | None:
        """Resolve an outline destination (explicit, named or GoTo action) to a position."""
        if dest is None and action is not None:
            action = resolve1(action)
            dest = action.get("D") if isinstance(action, dict) else None
        dest = resolve1(dest)

        if isinstance(dest, PSLiteral | bytes | str):
            name = dest.name if isinstance(dest, PSLiteral) else dest
            try:
                dest = resolve1(doc.get_dest(name))
            except PDFDestinationNotFound:
                return None
        if isinstance(dest, dict):
            dest = resolve1(dest.get("D"))
        if not isinstance(dest, list) or not dest:
            return None

        page = page_index.get(getattr(dest[0], "objid", -1))
        if page is None:
            return None

        fit = dest[1].name if len(dest) > 1 and isinstance(dest[1], PSLiteral) else ""
        operand = _TOP_OPERAND.get(fit)
        top = resolve1(dest[operand]) if operand is not None and operand < len(dest) else None
        # No top means "this page", so the entry starts above everything on it.
        return (page, -float(top) if isinstance(top, int | float) else -math.inf)

    def _extract_content(
        self, pages: list[PDFPage], outline: list[tuple[_Position, list[str]]]
    ) -> list[ContentBlock]:
        """Lay out each page and emit ContentBlocks under their outline section."""
        starts = [position for position, _ in outline]
        resources = GlyphNameResourceManager()
        device = GlyphAwareAggregator(resources, laparams=LAParams(line_margin=_LINE_MARGIN))
        interpreter = PDFPageInterpreter(resources, device)
        bookmarks = [path[0] for _, path in outline]
        top = {i for i, (_, path) in enumerate(outline) if len(path) == 1}
        machine = {i for i in top if is_machine_made(bookmarks[i])}
        printed = self._printed_titles(interpreter, device, pages, outline, machine)
        renamed: set[int] = set()
        if machine:
            titled = self._rename_machine_made(outline, machine, printed)
            # Bookmarks such as "1" stay as they are and keep today's heading sizing.
            renamed = {i for i in machine if titled[i][1] != outline[i][1]}
            outline = titled

        blocks: list[ContentBlock] = []
        text_run: list[str] = []
        code_run: list[LTTextLine] = []
        run_path: list[str] = []

        def _flush() -> None:
            if text_run:
                blocks.append(
                    ContentBlock(content="\n\n".join(text_run), section_path=list(run_path))
                )
                text_run.clear()
            if code_run:
                blocks.append(
                    ContentBlock(
                        content=_listing_text(code_run),
                        content_type=ContentType.CODE,
                        section_path=list(run_path),
                    )
                )
                code_run.clear()

        # A displayed equation arrives as one short box per fragment.
        display_run: list[LTTextBox] = []

        def _settle() -> None:
            if not display_run:
                return
            if is_math_region(display_run):
                _flush()
                blocks.append(
                    ContentBlock(
                        content=render_region(display_run),
                        content_type=ContentType.MATH,
                        section_path=list(run_path),
                    )
                )
            else:
                # Equation numbers and number pairs read on with the text, as before.
                text_run.extend(_clean(_box_text(box)) for box in display_run)
            display_run.clear()

        margin_keys: list[dict[str, str]] = []
        pending: deque[tuple[int, LTPage]] = deque()
        heads = self._entry_headings(interpreter, device, pages, outline, renamed)
        chapter_size = _chapter_size(
            [size for i, (size, text) in heads.items() if _names(text, outline[i][1][0])]
        )
        # Headings that don't spell out their entry still size back matter, as before.
        back_size = chapter_size or max((size for size, _ in heads.values()), default=0.0)
        styled = _section_styled(outline, heads, chapter_size)
        # One real section bookmark anywhere means the outline lists sections; infer none.
        listed = any(is_section_bookmark(t) for _, path in outline for t in path[1:])
        candidates = set() if listed else {i for i in top if not styled[i]}
        printed |= self._printed_titles(
            interpreter, device, pages, outline, candidates - printed.keys()
        )
        chapters = _chapter_numbers(outline, bookmarks, candidates, printed)
        entered = -1
        unlisted: list[str] = []
        # Section titles inferred from numbered headings under the current chapter.
        inferred: list[str] = []
        # Glyph counts by size over the pages laid out so far: the book's body size is the mode.
        sizes: Counter[float] = Counter()
        # The chapter a top-level entry printed as a section heading belongs under.
        parent: list[str] = []

        def _emit(page_number: int, layout: LTPage) -> None:
            nonlocal run_path, entered, unlisted, parent, inferred
            nearby = range(
                max(0, page_number - _FURNITURE_WINDOW),
                min(len(margin_keys), page_number + _FURNITURE_WINDOW + 1),
            )
            others = [margin_keys[j] for j in nearby if j != page_number]
            body_size = sizes.most_common(1)[0][0] if sizes else 0.0
            # The page's paragraphs so far, whose columns keep a display run to one column.
            body: list[LTTextBox] = []
            run_span: Span | None = None

            for box in layout:
                if not isinstance(box, LTTextBox) or not box.get_text().strip():
                    continue
                if _in_margin(box, layout) and _is_furniture(box, others):
                    continue

                chars = _visible_chars(box)
                # Sideways text is margin furniture (arXiv's identifier stamp), not content.
                if 2 * sum(not char.upright for char in chars) > len(chars):
                    continue

                # A box belongs to the last bookmark above its midline.
                i = bisect_right(starts, (page_number, -(box.y0 + box.y1) / 2)) - 1
                path = outline[i][1] if i >= 0 else []
                size = max((char.size for char in chars), default=0.0)
                if i != entered:
                    entered = i
                    unlisted, inferred = [], []
                    if len(path) == 1 and not styled[i]:
                        parent = path
                elif (i < 0 or i == len(outline) - 1) and _is_unlisted_heading(
                    box, size, chapter_size if i < 0 else back_size
                ):
                    # Front or back matter (a foreword, a glossary) the outline leaves out.
                    unlisted = parent = [_WHITESPACE.sub(" ", _box_text(box)).strip()]
                    inferred = []
                if unlisted:
                    path = unlisted
                elif i >= 0 and styled[i] and parent:
                    path = parent + path
                elif i in chapters:
                    path = path + inferred
                if path != run_path:
                    _settle()
                    _flush()
                    run_path = path

                mono = _is_monospace(chars)
                if not mono and is_display_box(box):
                    if display_run and not in_span(box, run_span):
                        _settle()
                    if code_run:
                        _flush()
                    if not display_run:
                        run_span = column_of(box, body, layout)
                    display_run.append(box)
                    continue
                _settle()

                if mono:
                    # Consecutive code boxes are one listing: indented lines often land in
                    # boxes of their own.
                    if text_run:
                        _flush()
                    code_run.extend(line for line in box if isinstance(line, LTTextLine))
                else:
                    if code_run:
                        _flush()
                    body.append(box)
                    segments: list[tuple[list[str] | None, str]] = [(None, _clean(_box_text(box)))]
                    if i in chapters and not unlisted and not _in_margin(box, layout):
                        segments = _heading_segments(box, chapters[i], body_size)
                    for titles, text in segments:
                        if titles:
                            _flush()
                            for title in titles:
                                level = numbered_heading(title, chapters[i]) or 2
                                # Keep only shallower titles: a level 3 may have no level 2 above.
                                inferred = [
                                    t
                                    for t in inferred
                                    if (numbered_heading(t, chapters[i]) or 2) < level
                                ]
                                inferred.append(title)
                            run_path = outline[i][1] + inferred
                        if text:
                            text_run.append(text)
            # Rows are found by height, which means nothing across a page break.
            _settle()

        for page_number, page in enumerate(pages):
            layout = self._upright_layout(interpreter, device, page)
            margin_keys.append(_margin_keys(layout))
            if chapters:
                sizes.update(_size_counts(layout))
            pending.append((page_number, layout))
            if len(pending) > _FURNITURE_WINDOW:
                _emit(*pending.popleft())
        while pending:
            _emit(*pending.popleft())

        _flush()
        return blocks

    @staticmethod
    def _rename_machine_made(
        outline: list[tuple[_Position, list[str]]],
        machine: set[int],
        printed: dict[int, tuple[str | None, str | None]],
    ) -> list[tuple[_Position, list[str]]]:
        """The outline with machine-made top-level titles named from their printed headings."""
        prefix = shared_prefix([outline[i][1][0] for i in machine])
        renamed = {i: display_title(outline[i][1][0], prefix, *printed[i]) for i in machine}
        # Outline order is by position, so children find their chapter by its old title.
        by_title = {outline[i][1][0]: name for i, name in renamed.items()}
        return [
            (position, [renamed.get(i) or by_title.get(path[0], path[0]), *path[1:]])
            for i, (position, path) in enumerate(outline)
        ]

    def _printed_titles(
        self,
        interpreter: PDFPageInterpreter,
        device: GlyphAwareAggregator,
        pages: list[PDFPage],
        outline: list[tuple[_Position, list[str]]],
        entries: set[int],
    ) -> dict[int, tuple[str | None, str | None]]:
        """(bare chapter number, title) printed under each listed top-level entry."""
        read: dict[int, list[tuple[float, str]]] = {i: [] for i in entries}
        for i, size, box in self._opening_boxes(interpreter, device, pages, outline, entries):
            read[i].append((size, _text_at_size(box, size)))
        printed: dict[int, tuple[str | None, str | None]] = {}
        for i, boxes in read.items():
            numbers = [box for box in boxes if _DIGITS.fullmatch(box[1])]
            words = [box for box in boxes if not _DIGITS.fullmatch(box[1])]
            size, text = max(words, key=lambda box: box[0], default=(0.0, ""))
            big = max(numbers, key=lambda box: box[0], default=None)
            # A bare number smaller than the title, or with none, is a stray such as a table cell.
            number = big[1] if big and size > 0 and big[0] >= size else None
            # A title is short and set above the text after it; body text alone has none.
            heading = text.count("\n") < 3 and any(s < size - 0.5 for s, _ in words)
            printed[i] = (number, _WHITESPACE.sub(" ", text) if heading else None)
        return printed

    def _entry_headings(
        self,
        interpreter: PDFPageInterpreter,
        device: GlyphAwareAggregator,
        pages: list[PDFPage],
        outline: list[tuple[_Position, list[str]]],
        renamed: set[int],
    ) -> dict[int, tuple[float, str]]:
        """(font size, text) of the heading box under each top-level outline entry."""
        top = {i for i, (_, path) in enumerate(outline) if len(path) == 1}
        heads: dict[int, tuple[float, str]] = {}
        for i, size, box in self._opening_boxes(interpreter, device, pages, outline, top):
            text = _box_text(box).strip()
            # A renamed entry's heading is its printed title, not the bare number beside it.
            if i in renamed and _DIGITS.fullmatch(text):
                continue
            if size > heads.get(i, (0.0, ""))[0]:
                heads[i] = (size, text)
        return heads

    def _opening_boxes(
        self,
        interpreter: PDFPageInterpreter,
        device: GlyphAwareAggregator,
        pages: list[PDFPage],
        outline: list[tuple[_Position, list[str]]],
        entries: set[int],
    ) -> Iterator[tuple[int, float, LTTextBox]]:
        """(entry, font size, box) of the first few non-margin boxes under each listed entry."""
        starts = [position for position, _ in outline]
        seen: dict[int, int] = {}
        for page_number in sorted({outline[i][0][0] for i in entries}):
            layout = self._upright_layout(interpreter, device, pages[page_number])
            for box in layout:
                if not isinstance(box, LTTextBox) or not box.get_text().strip():
                    continue
                chars = _visible_chars(box)
                if _in_margin(box, layout) or 2 * sum(not c.upright for c in chars) > len(chars):
                    continue
                i = bisect_right(starts, (page_number, -(box.y0 + box.y1) / 2)) - 1
                if i in entries and seen.get(i, 0) < _HEADING_BOXES:
                    seen[i] = seen.get(i, 0) + 1
                    size = max((char.size for char in chars), default=0.0)
                    yield i, size, box

    def _upright_layout(
        self, interpreter: PDFPageInterpreter, device: GlyphAwareAggregator, page: PDFPage
    ) -> LTPage:
        """Lay out a rotated page with its /Rotate or without, whichever reads upright.

        /Rotate alone doesn't say which way text runs: pdflscape pre-rotates content
        to cancel it, while a page turned in a viewer keeps its content as drawn.
        """
        interpreter.process_page(page)
        layout = device.get_result()
        upright, total = self._upright_counts(layout)
        if not page.rotate or 2 * upright >= total:
            return layout

        original, page.rotate = page.rotate, 0
        interpreter.process_page(page)
        unrotated = device.get_result()
        page.rotate = original
        return unrotated if self._upright_counts(unrotated)[0] > upright else layout

    def _upright_counts(self, layout: LTPage) -> tuple[int, int]:
        """(upright, total) visible characters across the page's text boxes."""
        chars = [
            char for box in layout if isinstance(box, LTTextBox) for char in _visible_chars(box)
        ]
        return sum(char.upright for char in chars), len(chars)


def _box_text(box: LTTextBox) -> str:
    """The box's text with ligatures spelled out and the stray spaces after them dropped."""
    parts: list[str] = []
    for line in box:
        if not isinstance(line, LTTextLine):
            continue
        items = list(line)
        for k, item in enumerate(items):
            if 0 < k < len(items) - 1 and _is_ligature_space(items[k - 1], item, items[k + 1]):
                continue
            parts.append(item.get_text())
    return expand_ligatures("".join(parts))


def _is_ligature_space(before: object, space: object, after: object) -> bool:
    """Whether space is a glyph after a ligature that overlaps the letter following it."""
    return (
        isinstance(space, LTChar)
        and space.get_text().isspace()
        and isinstance(before, LTChar)
        and before.get_text() in _LIGATURE_CHARS
        and isinstance(after, LTChar)
        and not after.get_text().isspace()
        and after.x0 - before.x1 < _LIGATURE_SPACE_GAP * space.width
    )


def _visible_chars(box: LTTextBox) -> list[LTChar]:
    """The box's non-whitespace glyphs, which carry font and orientation."""
    return [
        char
        for line in box
        if isinstance(line, LTTextLine)
        for char in line
        if isinstance(char, LTChar) and not char.get_text().isspace()
    ]


def _clean(text: str) -> str:
    """Box text as one paragraph, with words broken across lines rejoined."""
    text = _SOFT_HYPHEN_BREAK.sub("", text)
    text = _KEPT_HYPHEN_BREAK.sub("-", text)
    return _WHITESPACE.sub(" ", expand_ligatures(text)).strip()


def _chapter_numbers(
    outline: list[tuple[_Position, list[str]]],
    bookmarks: list[str],
    candidates: set[int],
    printed: dict[int, tuple[str | None, str | None]],
) -> dict[int, str]:
    """The known chapter number of each candidate entry that can take inferred sections."""
    chapters: dict[int, str] = {}
    for i in candidates:
        title = outline[i][1][0]
        number = chapter_number(title, printed[i][0]) or bookmark_chapter(bookmarks[i])
        # A flat outline's "1.1 Terms" entry is a section itself, not chapter 1.
        if number and numbered_heading(title, number) is None:
            chapters[i] = number
    return chapters


def _size_counts(layout: LTPage) -> Counter[float]:
    """How many glyphs the page sets at each size, to the nearest 0.5pt."""
    return Counter(
        round(char.size * 2) / 2
        for box in layout
        if isinstance(box, LTTextBox)
        for char in _visible_chars(box)
    )


def _line_size(line: LTTextLine) -> float:
    """Median glyph size, so one large symbol doesn't make a body line a heading."""
    sizes = [c.size for c in line if isinstance(c, LTChar) and not c.get_text().isspace()]
    return statistics.median(sizes) if sizes else 0.0


def _heading_segments(
    box: LTTextBox, chapter: str, body_size: float
) -> list[tuple[list[str] | None, str]]:
    """The box's lines as (section titles that start here, or None, text) runs.

    A heading line is large and numbered for the chapter; same-size lines after it
    continue its title. The text keeps each heading as printed, as its own paragraph.
    """
    segments: list[tuple[list[str] | None, str]] = []
    titles: list[str] | None = None
    shown: list[str] = []
    text: list[str] = []
    # (as printed, without footnote markers) per line of the heading being read.
    heading: list[tuple[str, str]] = []
    heading_size = 0.0

    def _close_heading() -> None:
        nonlocal titles
        if heading:
            titles = [*(titles or []), _clean("\n".join(bare for _, bare in heading))]
            shown.append(_clean("".join(raw for raw, _ in heading)))
            heading.clear()

    def _close_segment() -> None:
        nonlocal titles, shown, text
        if titles or text:
            body = [_clean("".join(text))] if text else []
            segments.append((titles, "\n\n".join([*shown, *body])))
        titles, shown, text = None, [], []

    for line in (line for line in box if isinstance(line, LTTextLine)):
        line_text = line.get_text()
        size = _line_size(line)
        if size >= _SECTION_HEADING_RATIO * body_size and numbered_heading(
            line_text.strip(), chapter
        ):
            _close_heading()
            if text:
                _close_segment()
            heading.append((line_text, _line_at_size(line, size).strip()))
            heading_size = size
        elif heading and abs(size - heading_size) <= 0.5 and not _LETTERED.match(line_text):
            heading.append((line_text, _line_at_size(line, size).strip()))
        else:
            _close_heading()
            text.append(line_text)
    _close_heading()
    _close_segment()
    return segments


def _text_at_size(box: LTTextBox, size: float) -> str:
    """The box's text without raised glyphs set well below size, such as a footnote marker."""
    return "".join(
        _line_at_size(line, size) for line in box if isinstance(line, LTTextLine)
    ).strip()


def _line_at_size(line: LTTextLine, size: float) -> str:
    small = _MARKER_SIZE_RATIO * size
    floors = [c.y0 for c in line if isinstance(c, LTChar) and c.size > small]
    if not floors:
        return line.get_text()
    # A smaller glyph on the baseline sits slightly higher; a marker clears that.
    top = statistics.median(floors) + _MARKER_RISE * size
    return "".join(
        item.get_text()
        for item in line
        if not (isinstance(item, LTChar) and item.size <= small and item.y0 > top)
    )


def _is_unlisted_heading(box: LTTextBox, size: float, chapter_size: float) -> bool:
    """A short single line set like the outline's chapter headings (not a larger title)."""
    lines = [line for line in box if isinstance(line, LTTextLine)]
    return (
        chapter_size > 0
        and abs(size - chapter_size) <= 0.5
        and len(lines) == 1
        and len(_box_text(box).split()) <= 8
    )


def _section_styled(
    outline: list[tuple[_Position, list[str]]],
    heads: dict[int, tuple[float, str]],
    chapter_size: float,
) -> list[bool]:
    """Per entry: is its top-level entry printed as a section heading, not a chapter one?

    Only a heading that names its entry counts; a bookmark landing on other text says
    nothing about its level.
    """
    styled: list[bool] = []
    current, top = False, ""
    for i, (_, path) in enumerate(outline):
        if len(path) == 1:
            size, text = heads.get(i, (chapter_size, ""))
            section_sized = size < _SECTION_SIZE_RATIO * chapter_size
            named = _names(text, path[0]) and not is_boilerplate_section(path)
            current, top = section_sized and named, path[0]
        styled.append(current and path[0] == top)
    return styled


def _chapter_size(sizes: list[float]) -> float:
    """The largest heading size at least two entries share, so one title page can't set it."""
    shared = [s for s in sizes if sum(abs(s - t) <= 0.5 for t in sizes) >= 2]
    return max(shared or sizes, default=0.0)


def _names(text: str, title: str) -> bool:
    """Whether one of a heading's first two lines is the title, or most of it when it wraps."""
    title = _CHAPTER_PREFIX.sub("", _plain(title))
    for line in text.split("\n")[:2]:
        line = _CHAPTER_PREFIX.sub("", _plain(line))
        # A bare numeral ("IV") starts its title too, but says nothing about the heading.
        if line and title.startswith(line) and 2 * len(line) >= len(title):
            return True
    return False


def _plain(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip(" 0123456789.").casefold()


def _is_monospace(chars: list[LTChar]) -> bool:
    return bool(chars) and 2 * sum(is_monospace_font(c.fontname) for c in chars) > len(chars)


def _in_margin(box: LTTextBox, page: LTPage) -> bool:
    band = page.height * _MARGIN_FRACTION
    return box.y0 >= page.y1 - band or box.y1 <= page.y0 + band


def _furniture_key(box: LTTextBox) -> str | None:
    """Box text without page numbers or spacing, so "Contents • iv" matches "Contents • v".

    A bare page number keys as ""; number-only text such as a table row keys as None.
    A monospace box keys, under its own prefix, only as a single line with a digit (a
    typesetter's page slug); other code keys as None.
    """
    if _is_monospace(_visible_chars(box)):
        text = box.get_text()
        lines = [line for line in box if isinstance(line, LTTextLine)]
        if len(lines) != 1 or not any(c.isdigit() for c in text):
            return None
        # Code reads "x" and "v" as names, so only a "Page iv" tail loses its roman numeral.
        key = _WHITESPACE.sub("", _DIGITS.sub("", _SLUG_TAIL.sub("Page", text))).lower()
        return _MONO_KEY + key if key else None
    text = box.get_text()
    if _PAGE_NUMBER.fullmatch(_WHITESPACE.sub("", text)):
        return ""
    return _WHITESPACE.sub("", _PAGE_NUMBER_TOKEN.sub("", text)).lower() or None


def _margin_keys(layout: LTPage) -> dict[str, str]:
    """Furniture keys of a page's margin boxes, mapped to the box's raw text."""
    keys: dict[str, str] = {}
    for box in layout:
        if isinstance(box, LTTextBox) and _in_margin(box, layout):
            key = _furniture_key(box)
            if key is not None:
                keys[key] = box.get_text()
    return keys


def _is_furniture(box: LTTextBox, others: list[dict[str, str]]) -> bool:
    key = _furniture_key(box)
    if key is None:
        return False
    if not key.startswith(_MONO_KEY):
        return any(key in keys for keys in others)
    # A slug's number changes: identical text is code, not a stamp.
    text = box.get_text()
    needed = 1 if _SLUG_TAIL.search(text) else _MONO_RECURRENCE
    return sum(key in keys and keys[key] != text for keys in others) >= needed


def _listing_text(lines: list[LTTextLine]) -> str:
    """Rebuild a code listing, turning each line's x-offset into leading spaces.

    pdfminer only emits spaces that exist as glyphs, and typeset listings usually
    indent by position instead.
    """
    left = min(line.x0 for line in lines)
    widths = [char.width for line in lines for char in line if isinstance(char, LTChar)]
    char_width = statistics.median(widths) if widths else 0.0
    rebuilt = []
    for line in lines:
        indent = round((line.x0 - left) / char_width) if char_width else 0
        rebuilt.append(" " * indent + line.get_text().rstrip())
    return expand_ligatures("\n".join(rebuilt))
