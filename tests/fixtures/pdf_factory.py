"""Factory functions for creating test PDF files with reportlab."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from reportlab.pdfgen.canvas import Canvas

# Courier's advance width is 0.6 em, so 6pt per character at 10pt.
_COURIER_10_WIDTH = 6.0


@dataclass
class Heading:
    text: str
    level: int = 1
    # False draws the heading without an outline entry, like back matter a publisher left out.
    bookmark: bool = True
    size: float = 14
    # The outline entry's title, when it differs from the printed heading.
    outline_text: str | None = None


@dataclass
class Para:
    lines: list[str]
    # Baseline to baseline; 18pt on 11pt type leaves a gap past pdfminer's default line_margin.
    leading: float = 14


@dataclass
class Lines:
    """One line per (text, size) at x=72, at a fixed leading so pdfminer keeps them in one box."""

    lines: list[tuple[str, float]]
    leading: float = 14


@dataclass
class Code:
    """Courier lines. With positional_indent, leading spaces become an x-offset
    instead of space glyphs, as typeset listings usually do it."""

    lines: list[str]
    positional_indent: bool = False


@dataclass
class Stamp:
    """Text rotated 90° in the left margin, like arXiv's identifier stamp."""

    text: str


@dataclass
class Footnote:
    """Text in the bottom margin of the current page only."""

    text: str
    font: str = "Times-Roman"
    size: float = 8


@dataclass
class ChapterOpening:
    """A chapter title at x=72 with its bare number at x=500 on the same band, bookmarked
    under bookmark. An empty title draws nothing, leaving only the bookmark. marker is a
    small superscript after the title, like a footnote mark."""

    number: str | None
    title: str
    bookmark: str
    title_size: float = 32
    number_size: float = 48
    marker: str = ""


class PageBreak:
    pass


Item = Heading | ChapterOpening | Para | Lines | Code | Stamp | Footnote | PageBreak

# Enough body text (200+ characters) for parse_book to fingerprint the content.
DEFAULT_ITEMS: list[Item] = [
    Heading("Chapter 1: Basics"),
    Para(["Intro text for the basics chapter.", "It sets out the terms later chapters use."]),
    Heading("Chapter 2: Storage"),
    Para(["Storage engines write data to disk.", "Logs and trees trade reads for writes."]),
    PageBreak(),
    Heading("2.1 Replication", level=2),
    Para(["Replication keeps copies of data on several nodes."]),
]


def create_test_pdf(
    output_path: Path,
    items: list[Item] | None = None,
    title: str = "Test PDF Book",
    author: str = "Test Author",
    outline: bool = True,
    rotation: int = 0,
    encrypt: str | None = None,
    header: str | None = None,
    footer: str | None = None,
    header_font: str = "Times-Roman",
) -> Path:
    """Draw items top-down, one line per string; headings become bookmarks when outline=True.

    rotation sets /Rotate on every page; encrypt sets a user password. header and
    footer go in the page margins on every page, with {page} or {roman} as the
    page number; header_font sets the header's font.
    """
    canvas = Canvas(str(output_path), encrypt=encrypt)
    canvas.setTitle(title)
    canvas.setAuthor(author)
    canvas.setPageRotation(rotation)
    # Body starts below the top tenth of an A4 page, where headers are treated as furniture.
    top = 740.0
    y = top
    page = 1

    def _furniture() -> None:
        if header:
            canvas.setFont(header_font, 8)
            canvas.drawString(72, 770, header.format(page=page, roman=_roman(page)))
        canvas.setFont("Times-Roman", 8)
        if footer:
            canvas.drawString(72, 20, footer.format(page=page, roman=_roman(page)))

    for n, item in enumerate(items if items is not None else DEFAULT_ITEMS):
        if isinstance(item, PageBreak):
            _furniture()
            canvas.showPage()
            page += 1
            canvas.setPageRotation(rotation)
            y = top
        elif isinstance(item, Stamp):
            canvas.saveState()
            canvas.setFont("Times-Roman", 20)
            canvas.translate(36, 250)
            canvas.rotate(90)
            canvas.drawString(0, 0, item.text)
            canvas.restoreState()
        elif isinstance(item, Footnote):
            canvas.setFont(item.font, item.size)
            canvas.drawString(72, 20, item.text)
        elif isinstance(item, Heading):
            y -= item.size - 4
            canvas.setFont("Times-Bold", item.size)
            canvas.drawString(72, y, item.text)
            if outline and item.bookmark:
                key = f"h{n}"
                canvas.bookmarkPage(key, fit="XYZ", top=y + item.size)
                canvas.addOutlineEntry(item.outline_text or item.text, key, level=item.level - 1)
            y -= item.size + 10
        elif isinstance(item, ChapterOpening):
            size = max(item.title_size, item.number_size if item.number else 0)
            y -= size - 4
            if item.title:
                canvas.setFont("Times-Bold", item.title_size)
                canvas.drawString(72, y, item.title)
                if item.marker:
                    width = canvas.stringWidth(item.title, "Times-Bold", item.title_size)
                    canvas.setFont("Times-Roman", item.title_size * 0.4)
                    canvas.drawString(72 + width, y + item.title_size * 0.4, item.marker)
            if item.number:
                canvas.setFont("Times-Bold", item.number_size)
                canvas.drawString(500, y, item.number)
            if outline:
                key = f"h{n}"
                canvas.bookmarkPage(key, fit="XYZ", top=y + size)
                canvas.addOutlineEntry(item.bookmark, key, level=0)
            y -= size + 10
        elif isinstance(item, Lines):
            for text, size in item.lines:
                canvas.setFont("Times-Roman", size)
                canvas.drawString(72, y, text)
                y -= item.leading
            y -= 16
        elif isinstance(item, Code):
            canvas.setFont("Courier", 10)
            for line in item.lines:
                if item.positional_indent:
                    text = line.lstrip(" ")
                    x = 72 + (len(line) - len(text)) * _COURIER_10_WIDTH
                else:
                    text, x = line, 72
                canvas.drawString(x, y, text)
                y -= 13
            y -= 16
        else:
            canvas.setFont("Times-Roman", 11)
            for line in item.lines:
                canvas.drawString(72, y, line)
                y -= item.leading
            y -= 16

    _furniture()
    canvas.save()
    return output_path


def _roman(n: int) -> str:
    numerals = [(10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")]
    out = ""
    for value, numeral in numerals:
        count, n = divmod(n, value)
        out += numeral * count
    return out


def create_blank_pdf(output_path: Path) -> Path:
    """A PDF with a page but no text layer, like an un-OCR'd scan."""
    canvas = Canvas(str(output_path))
    canvas.rect(72, 500, 200, 200, fill=1)
    canvas.save()
    return output_path


def create_landscape_pdf(output_path: Path) -> Path:
    """A portrait chapter page, then a /Rotate 90 page whose content is drawn
    pre-rotated so it reads upright once rotated — how LaTeX's pdflscape does it."""
    canvas = Canvas(str(output_path))
    canvas.setFont("Times-Bold", 14)
    canvas.drawString(72, 740, "Chapter 1")
    canvas.bookmarkPage("ch1", fit="XYZ", top=760)
    canvas.addOutlineEntry("Chapter 1", "ch1", level=0)
    canvas.setFont("Times-Roman", 11)
    canvas.drawString(72, 700, "Portrait body text.")
    canvas.showPage()

    canvas.setPageRotation(90)
    canvas.saveState()
    canvas.rotate(90)
    canvas.translate(0, -612)
    canvas.setFont("Times-Roman", 11)
    canvas.drawString(72, 500, "Landscape caption text.")
    canvas.restoreState()
    canvas.save()
    return output_path


def create_named_dest_pdf(output_path: Path) -> Path:
    """One page, bookmarked the way LaTeX hyperref does it: GoTo actions to named dests.

    "Preamble text." sits above every bookmark. Intro uses an /XYZ destination,
    Methods a /FitH one, and the third bookmark names a destination that does
    not exist.
    """
    content = (
        b"BT /F1 11 Tf 72 760 Td (Preamble text.) Tj ET\n"
        b"BT /F1 11 Tf 72 700 Td (Intro body text.) Tj ET\n"
        b"BT /F1 11 Tf 72 500 Td (Methods body text.) Tj ET\n"
    )
    return _write_raw_pdf(
        output_path,
        [
            b"<< /Type /Catalog /Pages 2 0 R /Outlines 5 0 R /Names << /Dests << /Names ["
            b"(sec.intro) << /D [3 0 R /XYZ 72 720 null] >> "
            b"(sec.methods) << /D [3 0 R /FitH 520] >>] >> >> >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
            b" /Resources << /Font << /F1 4 0 R >> >> /Contents 9 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman >>",
            b"<< /Type /Outlines /First 6 0 R /Last 8 0 R /Count 3 >>",
            b"<< /Title (Intro) /Parent 5 0 R /Next 7 0 R /A << /S /GoTo /D (sec.intro) >> >>",
            b"<< /Title (Methods) /Parent 5 0 R /Prev 6 0 R /Next 8 0 R"
            b" /A << /S /GoTo /D (sec.methods) >> >>",
            b"<< /Title (Missing) /Parent 5 0 R /Prev 7 0 R /A << /S /GoTo /D (sec.gone) >> >>",
            _stream(content),
            b"<< /Title (Named Dest Paper) >>",
        ],
        info=10,
    )


def create_cyclic_outline_pdf(output_path: Path) -> Path:
    """One page whose two bookmarks point /Next at each other — a malformed outline."""
    return _write_raw_pdf(
        output_path,
        [
            b"<< /Type /Catalog /Pages 2 0 R /Outlines 5 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
            b" /Resources << /Font << /F1 4 0 R >> >> /Contents 8 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman >>",
            b"<< /Type /Outlines /First 6 0 R /Last 7 0 R /Count 2 >>",
            b"<< /Title (A) /Parent 5 0 R /Next 7 0 R /Dest [3 0 R /XYZ 72 792 null] >>",
            b"<< /Title (B) /Parent 5 0 R /Prev 6 0 R /Next 6 0 R"
            b" /Dest [3 0 R /XYZ 72 792 null] >>",
            _stream(b"BT /F1 11 Tf 72 700 Td (Body text.) Tj ET\n"),
        ],
    )


@dataclass
class LigatureLine:
    """One TJ operand array (the bytes between [ and ]), drawn with ligature glyphs.

    \\001 is fi, \\002 fl and \\003 ffi.
    """

    tj: bytes
    heading: bool = False
    bookmark: str | None = None


_LIGATURE_ENCODING = (
    b"/Encoding << /Type /Encoding /BaseEncoding /WinAnsiEncoding /Differences [1 /fi /fl /ffi] >>"
)


def create_ligature_pdf(output_path: Path, lines: list[LigatureLine]) -> Path:
    """One page of lines from y=740; headings are Times-Bold 16pt, body Times-Roman 11pt.

    reportlab can't draw ligature glyphs, so this PDF is written by hand.
    """
    content = bytearray()
    entries: list[tuple[str, int]] = []
    y, previous_heading = 780, True
    for line in lines:
        # Body lines 14pt apart join one paragraph; 40pt keeps a heading its own box.
        y -= 40 if line.heading or previous_heading else 14
        previous_heading = line.heading
        font = b"/F2 16" if line.heading else b"/F1 11"
        content += b"BT %s Tf 72 %d Td [%s] TJ ET\n" % (font, y, line.tj)
        if line.bookmark:
            entries.append((line.bookmark, y + 16))

    first = 7
    outline_items = [
        b"<< /Title %s /Parent 6 0 R%s%s /Dest [3 0 R /XYZ 72 %d null] >>"
        % (
            _pdf_string(title),
            b" /Prev %d 0 R" % (first + n - 1) if n else b"",
            b" /Next %d 0 R" % (first + n + 1) if n < len(entries) - 1 else b"",
            top,
        )
        for n, (title, top) in enumerate(entries)
    ]
    outline_ref = b" /Outlines 6 0 R" if entries else b""
    return _write_raw_pdf(
        output_path,
        [
            b"<< /Type /Catalog /Pages 2 0 R%s >>" % outline_ref,
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
            b" /Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents %d 0 R >>"
            % (first + len(entries)),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman %s >>" % _LIGATURE_ENCODING,
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Bold %s >>" % _LIGATURE_ENCODING,
            b"<< /Type /Outlines /First %d 0 R /Last %d 0 R /Count %d >>"
            % (first, first + len(entries) - 1, len(entries)),
            *outline_items,
            _stream(bytes(content)),
        ],
    )


def _pdf_string(text: str) -> bytes:
    """A PDF text string; non-ASCII goes as UTF-16BE hex with a byte-order mark."""
    if text.isascii():
        return b"(%s)" % text.encode()
    return b"<FEFF%s>" % text.encode("utf-16-be").hex().upper().encode()


@dataclass
class Run:
    """A text run at (x, y); text is written as latin-1 bytes, so "\x01" is code 1."""

    x: float
    y: float
    text: str
    font: str = "F1"
    size: float = 10


def _pi_font(base_font: bytes, differences: bytes | None, to_unicode: int | None = None) -> bytes:
    encoding = b" /Encoding << /Differences [%s] >>" % differences if differences else b""
    widths = b" /FirstChar 1 /LastChar 126 /Widths [" + b" ".join([b"600"] * 126) + b"]"
    cmap = b" /ToUnicode %d 0 R" % to_unicode if to_unicode else b""
    # pdfminer names each glyph's font from its descriptor, as an embedded font has one.
    descriptor = (
        b" /FontDescriptor << /Type /FontDescriptor /FontName /%s /Flags 4"
        b" /FontBBox [0 0 1000 1000] >>" % base_font
    )
    return (
        b"<< /Type /Font /Subtype /Type1 /BaseFont /"
        + base_font
        + widths
        + encoding
        + cmap
        + descriptor
        + b" >>"
    )


# Object id of the one ToUnicode stream, right after the fonts.
_TO_UNICODE_ID = 14

_RUN_FONTS = [
    b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman >>",
    _pi_font(
        b"ABCDEF+MathematicalPi-One",
        b"1 /H11005 /H11001 /H9258 /H11128 /H99999 /H11002 /H9271 /H9262",
    ),
    _pi_font(b"GHIJKL+OtherPi", b"1 /Q123"),
    _pi_font(b"MNOPQR+MathematicalPi-Three", None),
    # pdfminer reads bare Symbol codes as Latin-1, so name the glyph as embedded subsets do.
    b"<< /Type /Font /Subtype /Type1 /BaseFont /Symbol"
    b" /Encoding << /Differences [126 /similar 163 /lessequal 174 /arrowright 180 /multiply"
    b" 182 /partialdiff 186 /equivalence 187 /approxequal 217 /logicaland] >> >>",
    # F6-F10: fonts whose own maps name the wrong characters, except F9's, which is right.
    _pi_font(b"AAAAAA+MathematicalPi-One", b"1 /H11005 /H9260 /H99999 /space", _TO_UNICODE_ID),
    _pi_font(b"BBBBBB+MathematicalPiOneOblique", b"1 /r /Q"),
    _pi_font(b"CCCCCC+ProgressivePi", None),
    _pi_font(b"DDDDDD+MathematicalPiLTStd", b"5 /Delta", _TO_UNICODE_ID),
    _pi_font(b"EEEEEE+Times-PhoneticIPA", b"6 /gcursive", _TO_UNICODE_ID),
    b"<< /Type /Font /Subtype /Type1 /BaseFont /Symbol >>",
]
_TO_UNICODE = (
    b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
    b"1 begincodespacerange <00> <FF> endcodespacerange\n"
    b"6 beginbfchar <01> <0035> <02> <0021> <03> <0037> <04> <0020> <05> <2206> <06> <01F1>"
    b" endbfchar\nendcmap end end\n"
)


def create_runs_pdf(
    output_path: Path,
    pages: list[list[Run]],
    outline: list[tuple[str, int, float]] | None = None,
) -> Path:
    """Place text runs at exact coordinates in fonts F1-F11, with an optional flat outline.

    Outline tuples are (title, page index, top y). Object layout: 1 catalog,
    2 pages, 3-13 fonts, 14 ToUnicode, then a page and its content stream per page, then outlines.
    """
    outline = outline or []
    page_ids = [15 + 2 * i for i in range(len(pages))]
    outline_root = 15 + 2 * len(pages)
    resources = b" /Resources << /Font << " + b" ".join(
        b"/F%d %d 0 R" % (i + 1, i + 3) for i in range(len(_RUN_FONTS))
    )
    resources += b" >> >>"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R"
        + (b" /Outlines %d 0 R" % outline_root if outline else b"")
        + b" >>",
        b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % i for i in page_ids) + b"]"
        b" /Count %d >>" % len(pages),
        *_RUN_FONTS,
        _stream(_TO_UNICODE),
    ]
    for page_id, runs in zip(page_ids, pages, strict=True):
        content = b"".join(
            b"BT /%s %g Tf %g %g Td <%s> Tj ET\n"
            % (run.font.encode(), run.size, run.x, run.y, run.text.encode("latin-1").hex().encode())
            for run in runs
        )
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
            + resources
            + b" /Contents %d 0 R >>" % (page_id + 1)
        )
        objects.append(_stream(content))
    if outline:
        first = outline_root + 1
        last = outline_root + len(outline)
        objects.append(
            b"<< /Type /Outlines /First %d 0 R /Last %d 0 R /Count %d >>"
            % (first, last, len(outline))
        )
        for i, (title, page, top) in enumerate(outline):
            item = outline_root + 1 + i
            links = b""
            if i > 0:
                links += b" /Prev %d 0 R" % (item - 1)
            if i < len(outline) - 1:
                links += b" /Next %d 0 R" % (item + 1)
            objects.append(
                b"<< /Title (%s) /Parent %d 0 R%s /Dest [%d 0 R /XYZ 72 %g null] >>"
                % (title.encode("latin-1"), outline_root, links, page_ids[page], top)
            )
    return _write_raw_pdf(output_path, objects)


def _stream(content: bytes) -> bytes:
    return b"<< /Length %d >>\nstream\n" % len(content) + content + b"endstream"


def _write_raw_pdf(output_path: Path, objects: list[bytes], info: int | None = None) -> Path:
    """Write numbered objects (1-based, in order) with a valid xref; object 1 is the catalog.

    reportlab can't produce named destinations or malformed outlines, so these
    fixtures are written by hand.
    """
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    info_ref = b" /Info %d 0 R" % info if info is not None else b""
    out += b"trailer\n<< /Size %d /Root 1 0 R%s >>\n" % (len(objects) + 1, info_ref)
    out += b"startxref\n%d\n%%%%EOF\n" % xref

    output_path.write_bytes(bytes(out))
    return output_path
