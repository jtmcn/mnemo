"""Content extraction logic for EPUB HTML items."""

from __future__ import annotations

import itertools
import logging
import posixpath
import re
import warnings
from dataclasses import dataclass, field, replace
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote

from bs4 import BeautifulSoup, Tag, XMLParsedAsHTMLWarning
from bs4.element import CData, NavigableString
from PIL import Image

from mnemo.epub._classify import (
    _detect_code_language,
    _is_code_block,
    _is_diagram,
    _is_math,
)
from mnemo.epub._models import (
    FRONT_MATTER_STEMS,
    MATHML_ELEMENTS,
)
from mnemo.epub._scripts import inline_scripts, script_classes
from mnemo.figures.text import placeholder_text
from mnemo.models import ContentType
from mnemo.parsing.models import ContentBlock, FigureImage

# EPUB content is XHTML but lxml HTML parser handles real-world EPUBs better
warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from ebooklib.epub import EpubBook

logger = logging.getLogger(__name__)


def _infer_front_matter_label(href: str) -> list[str] | None:
    """Infer a section label for unmapped spine items via filename heuristics.

    Tries exact stem match, then prefix/suffix matching against FRONT_MATTER_STEMS.
    Returns None if no match found (content remains unlabeled).

    Args:
        href: EPUB item href (e.g., "OEBPS/cover.xhtml", "preface_01.xhtml")

    Returns:
        Single-element section path or None
    """
    stem = Path(href).stem.lower()
    # Exact match
    if stem in FRONT_MATTER_STEMS:
        return [FRONT_MATTER_STEMS[stem]]
    # Prefix/suffix match (e.g., "preface_01", "cover2")
    for key, label in FRONT_MATTER_STEMS.items():
        if stem.startswith(key) or stem.endswith(key):
            return [label]
    return None


def file_sections(
    toc_mapping: dict[str, list[str]], href: str
) -> tuple[list[str], dict[str, list[str]]]:
    """A file's TOC path and its "#fragment" entries by id.

    A file the TOC reaches only through fragments takes its first one's path.
    """
    prefix = f"{href}#"
    anchors = {k[len(prefix) :]: v for k, v in toc_mapping.items() if k.startswith(prefix)}
    own = toc_mapping.get(href)
    if own:
        # Drop entries from another branch (a List of Figures pointing at a figure).
        parents = {tuple(own), *(tuple(p) for p in anchors.values())}
        anchors = {
            k: p
            for k, p in anchors.items()
            if p[: len(own)] == own or tuple(p[:-1]) in parents or own[: len(p) - 1] == p[:-1]
        }
    path = own or next(iter(anchors.values()), [])
    return list(path), anchors


def extract_content(
    epub_book: EpubBook,
    toc_mapping: dict[str, list[str]],
    default_language: str | None = None,
    cover_href: str | None = None,
) -> list[ContentBlock]:
    """Extract content blocks from EPUB items with type detection.

    Iterates through EPUB items in spine order, parsing HTML and detecting
    content types (code, tables, diagrams, math, figures, text).

    Args:
        epub_book: Parsed EPUB book object from ebooklib
        toc_mapping: Mapping of item hrefs to section paths
        default_language: Default language for untagged code blocks
        cover_href: Manifest href of the cover image, never taken as a figure

    Returns:
        List of ContentBlock items in document order
    """
    import ebooklib

    blocks: list[ContentBlock] = []
    # TOC paths corrected from their headings, shared so later entries see the fix.
    retitled: dict[tuple[str, ...], list[str]] = {}
    figures = _Figures(epub_book, cover_href)
    classes = script_classes(
        _decoded(item.get_content()) for item in epub_book.get_items_of_type(ebooklib.ITEM_STYLE)
    )

    # Get items in spine order
    spine_items = []
    for item_ref in epub_book.spine:
        item_id = item_ref[0] if isinstance(item_ref, tuple) else item_ref
        if item_id == "nav":
            continue
        item = epub_book.get_item_with_id(item_id)
        if item and item.get_type() == ebooklib.ITEM_DOCUMENT:
            spine_items.append(item)

    # Process each document item
    for item in spine_items:
        href = item.get_name()
        section_path, anchors = file_sections(toc_mapping, href)

        # PARSE-03: infer label for front-matter items not in TOC
        if not section_path:
            inferred = _infer_front_matter_label(href)
            if inferred:
                section_path = inferred

        # A headingless file outside the TOC continues the one before (index1.html).
        if not section_path and blocks:
            section_path = list(blocks[-1].section_path)

        # Last-resort fallback: use filename stem as section label
        if not section_path:
            stem = Path(href).stem
            label = stem.replace("-", " ").replace("_", " ").title()
            if label:
                section_path = [label]

        # Parse HTML content
        soup = BeautifulSoup(_decoded(item.get_content()), "lxml")

        # Find body content
        body = soup.find("body")
        if not body:
            continue

        inline_scripts(body, classes)

        # Extract blocks from body
        cursor = _SectionCursor(section_path, anchors, retitled=retitled)
        item_blocks = _extract_blocks_from_element(body, cursor, href, default_language, figures)
        blocks.extend(item_blocks)

    return blocks


def _decoded(content: str | bytes) -> str:
    return content.decode("utf-8", errors="replace") if isinstance(content, bytes) else content


@dataclass
class _SectionCursor:
    """Where extraction is in a file's TOC, so its headings nest under the right entry."""

    toc_path: list[str]
    anchors: dict[str, list[str]]
    # Level of the heading that names toc_path; None until one is seen.
    toc_level: int | None = None
    sub: list[tuple[int, str]] = field(default_factory=list)
    has_content: bool = False
    # toc_level came from a first heading that didn't name the entry.
    guessed: bool = False
    guessed_title: str = ""
    # Paths labelled under the guess, relabelled if it was a subsection after all.
    guessed_paths: list[list[str]] = field(default_factory=list)
    # toc_path came from an anchor, so the next heading is that entry's title.
    anchored: bool = False
    # Shared across copies and files: original TOC path -> corrected path.
    retitled: dict[tuple[str, ...], list[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.toc_path = self._corrected(self.toc_path)

    @property
    def path(self) -> list[str]:
        return self.toc_path + [title for _, title in self.sub]

    def label(self) -> list[str]:
        """The path for a block emitted now."""
        path = self.path
        if self.guessed:
            self.guessed_paths.append(path)
        return path

    def copy(self) -> _SectionCursor:
        return replace(self, toc_path=list(self.toc_path), sub=list(self.sub))

    def adopt(self, other: _SectionCursor) -> None:
        vars(self).update(vars(other))

    def retitle(self, toc_path: list[str], heading: str) -> list[str]:
        """toc_path, with its last title replaced by the heading if that fixes it."""
        path = self._corrected(toc_path)
        fixed = _fixed_title(toc_path[-1], heading) if toc_path else None
        if fixed is None:
            return path
        path = [*path[:-1], fixed]
        self.retitled[tuple(toc_path)] = path
        return path

    def _corrected(self, toc_path: list[str]) -> list[str]:
        for n in range(len(toc_path), 0, -1):
            fixed = self.retitled.get(tuple(toc_path[:n]))
            if fixed is not None:
                return [*fixed, *toc_path[n:]]
        return list(toc_path)

    def enter(self, toc_path: list[str], level: int | None = None) -> None:
        self.toc_path, self.toc_level, self.sub = self._corrected(toc_path), level, []
        self.has_content = self.guessed = False
        self.guessed_paths, self.anchored = [], level is None

    def heading(self, level: int, title: str) -> None:
        entry = _name_key(self.toc_path[-1]) if self.toc_path else ""
        key = _name_key(title)
        named = bool(entry and key) and (entry in key or key in entry)
        if self.toc_level is None:
            # The file's first heading restates its entry, even after a chapter-number line.
            if named or (entry and not self.has_content):
                self._restate(level, title, guessed=not (named or self.anchored))
                return
            if self.has_content:
                # Body text came first, so the entry's own title wasn't a heading.
                self.toc_level = level - 1
        elif level <= self.toc_level and self.has_content and self.guessed:
            if named:
                # The guess was a page before the title (a Part sharing the file).
                self._restate(level, title, guessed=False)
                return
            # A same-level heading after body text: the guessed title was a subsection.
            for path in self.guessed_paths:
                path.insert(len(self.toc_path), self.guessed_title)
            self.toc_level, self.guessed, self.guessed_paths = level - 1, False, []
        if self.toc_level is None or level <= self.toc_level:
            if self.has_content or not entry:
                self.enter(self.toc_path[:-1] + [title], level)
            else:
                # A second line of the title ("8", then "Instance Matching").
                self._restate(level, title, guessed=self.guessed)
            return
        while self.sub and self.sub[-1][0] >= level:
            self.sub.pop()
        self.sub.append((level, title))

    def _restate(self, level: int, title: str, guessed: bool) -> None:
        self.toc_level, self.guessed = level, guessed
        if guessed:
            self.guessed_title = title
        # A fuller heading ("Chapter 3: Best Practices" for "Best Practices") names the entry.
        if self.toc_path[-1].lower() in title.lower():
            self.toc_path[-1] = title
        elif _fixed_title(self.toc_path[-1], title):
            self.retitled[tuple(self.toc_path)] = [*self.toc_path[:-1], title]
            self.toc_path[-1] = title


def _name_key(name: str) -> str:
    """A heading or TOC title without case, punctuation or spacing ("8.4 Two-Step")."""
    return re.sub(r"\W+", "", name).lower()


def _fixed_title(toc_title: str, heading: str) -> str | None:
    """The heading, when the TOC title is it cut short or with a page number glued on."""
    entry, key = _name_key(toc_title), _name_key(heading)
    if not entry or not key or entry == key:
        return None
    if key.startswith(entry) or (entry.startswith(key) and entry[len(key) :].isdigit()):
        return heading
    return None


def _anchored_path(tag: Tag, anchors: dict[str, list[str]], deep: bool) -> list[str] | None:
    """The TOC path of a fragment id on tag (or, if deep, inside it), if any."""
    if not anchors:
        return None
    tags = [tag, *tag.find_all(id=True)] if deep else [tag]
    for t in tags:
        anchor = t.get("id")
        if isinstance(anchor, str) and anchor in anchors:
            return anchors[anchor]
    return None


_CONTAINER_TAGS = ("div", "section", "article", "aside", "blockquote", "figure")

_RASTER_TYPES = frozenset({"image/jpeg", "image/png", "image/gif"})
_MIN_FIGURE_PX = 64
# The number must hold a digit or be roman, so "Figure out" and "Example of" aren't labels.
_MARKER_RE = re.compile(r"^(Figure|Fig\.|Example|Plate)\s+([\w.-]*\d[\w.-]*|[IVXLC]+\b)")


@dataclass(frozen=True)
class _Raster:
    href: str
    data: bytes
    media_type: str
    width: int
    height: int


@dataclass
class _Figures:
    """Book-wide figure state: image lookups and "Image N" counts per section."""

    book: EpubBook
    cover_href: str | None
    counts: dict[tuple[str, ...], int] = field(default_factory=dict)
    rasters: dict[str, _Raster | None] = field(default_factory=dict)

    def raster(self, img: Tag, source_file: str) -> _Raster | None:
        """The image an <img> shows, if it is big enough to be a figure."""
        src = img.get("src")
        if not isinstance(src, str) or not src.strip():
            return None
        path = unquote(src.strip().split("#", 1)[0])
        href = posixpath.normpath(posixpath.join(posixpath.dirname(source_file), path))
        if href not in self.rasters:
            self.rasters[href] = self._load(href)
        return self.rasters[href]

    def _load(self, href: str) -> _Raster | None:
        item = self.book.get_item_with_href(href)
        if item is None:
            logger.debug("Skipping image %s: no manifest item", href)
            return None
        if href == self.cover_href:
            logger.debug("Skipping image %s: the cover", href)
            return None
        media_type = item.media_type
        if media_type not in _RASTER_TYPES:
            logger.debug("Skipping image %s: %s is not raster", href, media_type)
            return None
        content = item.get_content()
        data = content.encode() if isinstance(content, str) else content
        try:
            with Image.open(BytesIO(data)) as image:
                width, height = image.size
        except (OSError, Image.DecompressionBombError) as e:
            logger.debug("Skipping image %s: unreadable (%s)", href, e)
            return None
        if width < _MIN_FIGURE_PX or height < _MIN_FIGURE_PX:
            logger.debug("Skipping image %s: %dx%d is under 64 px", href, width, height)
            return None
        return _Raster(href, data, media_type, width, height)


def _marker(tag: Tag) -> tuple[str, str, bool] | None:
    """A figure label in tag, any caption with it, and whether tag holds only those."""
    if tag.name == "img" or tag.find("img"):
        return None
    text = _normalize_text(tag.get_text(" "))
    if not text:
        return None
    if "figure" in tag.get_attribute_list("class"):
        return *_caption_parts(text), True
    match = _MARKER_RE.match(text)
    if not match:
        return None
    label = match.group(0).rstrip(".:")
    return label, "", label == text.rstrip(".:")


def _caption_parts(caption: str) -> tuple[str, str]:
    """A caption as (label, rest): "Figure 3-1. Foo" gives ("Figure 3-1", "Foo")."""
    match = _MARKER_RE.match(caption)
    if not match:
        return caption, ""
    return match.group(0).rstrip(".:"), caption[match.end() :].lstrip(" .:-–—")


def _caption(tag: Tag) -> str:
    """The caption text of tag, or "" if it isn't a caption."""
    if tag.name != "figcaption" and "caption" not in tag.get_attribute_list("class"):
        return ""
    if tag.find("img"):
        return ""
    return _normalize_text(tag.get_text(" "))


# Content in their own right, never a caption, and never inside one.
_CONTENT_TAGS = (*_CONTAINER_TAGS, "pre", "table", "ul", "ol", "dl")
_BLOCK_TAGS = (*_CONTENT_TAGS, "p", "h1", "h2", "h3", "h4", "h5", "h6")


def _caption_below(following: list[Tag]) -> str:
    """A "Figure 4-1. Text" caption in a plain tag (O'Reilly's h6), unless an image follows it."""
    if not following or following[0].name in _CONTENT_TAGS or following[0].find("img"):
        return ""
    if following[0].find(_BLOCK_TAGS):
        return ""
    text = _normalize_text(following[0].get_text(" "))
    match = _MARKER_RE.match(text)
    # Caption punctuation after the number keeps prose ("Figure 4-1 shows") out.
    if not match or not (match.group(0).endswith((".", ":")) or text[match.end() :][:1] in ".:"):
        return ""
    if len(following) > 1 and (following[1].name == "img" or following[1].find("img")):
        return ""
    return text


def _tag_siblings(tag: Tag, before: bool, limit: int) -> list[Tag]:
    siblings = tag.previous_siblings if before else tag.next_siblings
    return list(itertools.islice((s for s in siblings if isinstance(s, Tag)), limit))


def _marker_candidates(holder: Tag, used_captions: set[int]) -> Iterator[Tag]:
    """Possible label elements before holder, nearest first.

    A marker labels its whole run of textless siblings (images, anchors) and captions.
    """
    in_run, seen = True, 0
    for sibling in holder.previous_siblings:
        if not isinstance(sibling, Tag):
            continue
        caption = _caption(sibling)
        if caption or not _normalize_text(sibling.get_text(" ")):
            if in_run:
                # A numbered caption above an image labels it, unless the image above took it.
                if caption and id(sibling) not in used_captions and _MARKER_RE.match(caption):
                    yield sibling
                    return
                continue
            if caption or sibling.name == "img" or sibling.find("img"):
                return
            continue
        in_run = False
        yield sibling
        seen += 1
        if seen == 2:
            return


_CREDIT_RE = re.compile(
    r"^(copyright|©|\(c\)|courtesy|photo\b|used by permission)|all rights reserved"
    r"|used by permission",
    re.IGNORECASE,
)


def _image_between(marker: Tag, holder: Tag) -> bool:
    """Whether an image sits between marker and holder, so holder isn't the run's first."""
    for sibling in holder.previous_siblings:
        if sibling is marker:
            return False
        if isinstance(sibling, Tag) and (sibling.name == "img" or sibling.find("img")):
            return True
    return False


def _cell_labels(img: Tag) -> tuple[str, str]:
    """(label, caption) from img's table cell, else from its row's imageless cells."""
    cell = img.find_parent(["td", "th"])
    if cell is None:
        return "", ""
    row = cell.find_parent("tr")
    others = [c for c in row.find_all(["td", "th"]) if not c.find("img")] if row else []
    for scope in ([cell], others):
        for tag in (t for c in scope for t in (c, *c.find_all(True))):
            caption = _caption(tag)
            if caption:
                return _caption_parts(caption)
        text = _normalize_text(" ".join(c.get_text(" ") for c in scope))
        if _MARKER_RE.match(text):
            return _caption_parts(text)
    return "", ""


def _extract_blocks_from_element(
    element: Tag,
    cursor: _SectionCursor,
    source_file: str,
    default_language: str | None,
    figures: _Figures | None = None,
    outer: Callable[[Tag], tuple[str, str] | None] | None = None,
) -> list[ContentBlock]:
    """Extract content blocks from an HTML element.

    Recursively processes elements, detecting content types and building
    ContentBlock instances. A nested container gets its own copy of the cursor,
    so its headings don't relabel what follows it.

    Args:
        element: BeautifulSoup Tag to process
        cursor: Section state, advanced by TOC anchors and headings
        source_file: Source EPUB item href
        default_language: Default language for untagged code
        figures: Book-wide figure state; None extracts no figures
        outer: The enclosing call's figure-label lookup, for an image alone in this element

    Returns:
        List of ContentBlock items
    """
    blocks: list[ContentBlock] = []
    current_text_parts: list[str] = []
    # The element each buffered part came from, so a figure marker can be taken back out.
    part_sources: list[Tag | None] = []
    # Element -> (TEXT block it was flushed into, that block's parts and their sources).
    flushed: dict[int, tuple[ContentBlock, list[str], list[Tag | None]]] = {}
    used_captions: set[int] = set()

    def buffer(text: str, source: Tag | None) -> None:
        current_text_parts.append(text)
        part_sources.append(source)

    def flush_text() -> None:
        if current_text_parts:
            text = _normalize_text(" ".join(current_text_parts))
            if text:
                emit(text, ContentType.TEXT)
                parts, sources = list(current_text_parts), list(part_sources)
                for source in sources:
                    if source is not None:
                        flushed[id(source)] = (blocks[-1], parts, sources)
            current_text_parts.clear()
            part_sources.clear()

    def unbuffer(marker: Tag) -> None:
        for i, source in enumerate(part_sources):
            if source is marker:
                del current_text_parts[i], part_sources[i]
                return
        entry = flushed.pop(id(marker), None)
        if entry is None:
            return
        block, parts, sources = entry
        i = next(i for i, source in enumerate(sources) if source is marker)
        del parts[i], sources[i]
        text = _normalize_text(" ".join(parts))
        if text:
            block.content = text
        else:
            blocks[:] = [b for b in blocks if b is not block]

    def sibling_labels(holder: Tag) -> tuple[str, str] | None:
        label, caption, later = "", "", False
        for sibling in _marker_candidates(holder, used_captions):
            above = _caption(sibling)
            if above:
                unbuffer(sibling)
                # The next caption belongs to the next image.
                return _caption_parts(above)
            found = _marker(sibling)
            if found:
                label, caption, whole = found
                later = _image_between(sibling, holder)
                if whole:
                    unbuffer(sibling)
                break
        following = _tag_siblings(holder, before=False, limit=2)
        below = _caption(following[0]) if following else ""
        if not below and not label:
            below = _caption_below(following)
        if below:
            used_captions.add(id(following[0]))
        # A later image of the run with its own descriptive caption is a figure of its own.
        if later and below and not _MARKER_RE.match(below) and not _CREDIT_RE.search(below):
            return below, ""
        if label:
            return label, " ".join(filter(None, (caption, below)))
        return _caption_parts(below) if below else None

    def figure_labels(holder: Tag) -> tuple[str, str] | None:
        """(label, caption) from holder's siblings, else from around this element."""
        found = sibling_labels(holder)
        if found is not None or outer is None:
            return found
        alone = not any(
            _normalize_text(c.get_text(" ") if isinstance(c, Tag) else str(c))
            for c in element.children
            if c is not holder
        )
        return outer(element) if alone else None

    def emit_figure(figures: _Figures, raster: _Raster, label: str, caption: str) -> None:
        path = cursor.label()
        if not label:
            key = tuple(path)
            figures.counts[key] = figures.counts.get(key, 0) + 1
            label = f"Image {figures.counts[key]}"
        image = FigureImage(
            raster.href, raster.data, raster.media_type, raster.width, raster.height, label, caption
        )
        blocks.append(
            ContentBlock(
                content=placeholder_text(label, caption),
                content_type=ContentType.FIGURE,
                section_path=path,
                source_file=source_file,
                figure=image,
            )
        )
        cursor.has_content = True

    def split_on_figures(holder: Tag) -> bool:
        """Emit holder's figures between its text; False if it has none."""
        if figures is None:
            return False
        imgs = [holder] if holder.name == "img" else holder.find_all("img")
        rasters = {id(img): figures.raster(img, source_file) for img in imgs}
        if not any(rasters.values()):
            return False
        label, caption = figure_labels(holder) or ("", "")
        for node in [holder] if holder.name == "img" else holder.descendants:
            raster = rasters.get(id(node))
            if raster is not None:
                flush_text()
                emit_figure(figures, raster, label, caption)
            elif type(node) in (NavigableString, CData):
                text = str(node).strip()
                if text:
                    buffer(text, None)
        return True

    def emit_inner_figures(holder: Tag) -> None:
        """Figures in a heading or table, after the block it became."""
        if figures is None:
            return
        for img in holder.find_all("img"):
            raster = figures.raster(img, source_file)
            if raster is not None:
                emit_figure(figures, raster, *_cell_labels(img))

    def emit(content: str, content_type: ContentType) -> None:
        blocks.append(
            ContentBlock(
                content=content,
                content_type=content_type,
                section_path=cursor.label(),
                source_file=source_file,
            )
        )
        cursor.has_content = True

    for child in element.children:
        if isinstance(child, NavigableString):
            text = str(child).strip()
            if text:
                buffer(text, None)
            continue

        if not isinstance(child, Tag) or id(child) in used_captions:
            continue

        tag_name = child.name.lower() if child.name else ""
        is_heading = tag_name in ("h1", "h2", "h3", "h4", "h5", "h6")
        is_container = tag_name in _CONTAINER_TAGS

        anchored = _anchored_path(child, cursor.anchors, deep=not is_container)
        if anchored is not None and not is_container:
            flush_text()
            if is_heading:
                anchored = cursor.retitle(anchored, " ".join(child.get_text(" ").split()))
            cursor.enter(anchored, int(tag_name[1]) if is_heading else None)
            if is_heading:
                emit_inner_figures(child)
                continue

        # Check for headings to update section path
        if is_heading:
            flush_text()
            heading_text = child.get_text(strip=True)
            if heading_text:
                cursor.heading(int(tag_name[1]), heading_text)
            emit_inner_figures(child)
            continue

        # Check for code blocks
        if _is_code_block(child):
            flush_text()
            code_block = _extract_code_block(child, cursor.label(), source_file, default_language)
            if code_block and code_block.content.strip():
                blocks.append(code_block)
                cursor.has_content = True
            continue

        # Check for diagrams (ASCII art in pre tags)
        if _is_diagram(child):
            flush_text()
            diagram_content = child.get_text()
            if diagram_content.strip():
                emit(diagram_content, ContentType.DIAGRAM)
            continue

        # Check for tables
        if tag_name == "table":
            flush_text()
            table_text = _table_to_text(child)
            if table_text.strip():
                emit(table_text, ContentType.TABLE)
            emit_inner_figures(child)
            continue

        # Check for math content
        if _is_math(child):
            flush_text()
            math_content = _extract_math(child)
            if math_content.strip():
                emit(math_content, ContentType.MATH)
            continue

        # Check for block-level elements that should be processed recursively
        if is_container:
            flush_text()
            nested = cursor.copy()
            if anchored is not None:
                nested.enter(anchored)
            nested_blocks = _extract_blocks_from_element(
                child, nested, source_file, default_language, figures, figure_labels
            )
            blocks.extend(nested_blocks)
            if nested_blocks:
                cursor.has_content = True
            else:
                # A wrapper holding only a heading or anchor (DocBook's titlepage div).
                cursor.adopt(nested)
            continue

        if split_on_figures(child):
            continue

        # For other elements, accumulate their text.
        # Use separator=" " so adjacent inline children (span, em, strong) produce
        # space-separated words instead of joined strings like "astrategy".
        text = child.get_text(separator=" ", strip=True)
        if text:
            buffer(text, child)

    flush_text()
    return blocks


def _extract_code_block(
    element: Tag,
    section_path: list[str],
    source_file: str,
    default_language: str | None,
) -> ContentBlock:
    """Extract code content from a code block element.

    Args:
        element: BeautifulSoup Tag containing code
        section_path: Current section path
        source_file: Source EPUB item href
        default_language: Default language for untagged code

    Returns:
        ContentBlock with CODE type
    """
    # Get language from various sources
    language = _detect_code_language(element) or default_language

    # Read the whole element: O'Reilly wraps each highlighted token in its own <code>.
    content = element.get_text().strip("\n")

    return ContentBlock(
        content=content,
        content_type=ContentType.CODE,
        section_path=list(section_path),
        language=language,
        source_file=source_file,
    )


def _extract_math(element: Tag) -> str:
    """Extract math content from element.

    Preserves raw notation (LaTeX, MathML) for later processing.

    Args:
        element: BeautifulSoup Tag containing math

    Returns:
        Math content string
    """
    tag_name = element.name.lower() if element.name else ""

    # MathML root element — return raw markup
    if tag_name == "math":
        return str(element)

    # Wrapper containing a <math> element — extract it
    math_root = element.find("math")
    if math_root:
        return str(math_root)

    # Bare MathML presentation elements without <math> wrapper —
    # return raw markup to preserve structure
    if element.find(list(MATHML_ELEMENTS)):
        return str(element)

    # LaTeX or plain-text math — concatenate without extra spaces
    return element.get_text(separator="")


_CELL_BLOCKS = ["p", "div", "li", "dt", "dd", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6"]


def _table_to_text(table: Tag) -> str:
    """Convert HTML table to searchable pipe-delimited text.

    Output format:
    | Header1 | Header2 |
    | ------- | ------- |
    | Cell1   | Cell2   |

    Args:
        table: BeautifulSoup table Tag

    Returns:
        Pipe-delimited table text
    """
    rows: list[list[str]] = []

    # Process all rows (thead and tbody)
    for tr in table.find_all("tr"):
        cells = []
        for td in tr.find_all(["th", "td"]):
            # Join as rendered: per-fragment strip drops spaces, a separator breaks code tables.
            for br in td.find_all("br"):
                br.replace_with(" ")
            for child in td.find_all(_CELL_BLOCKS):
                child.insert_after(" ")
            cell_text = _normalize_text(td.get_text())
            # Escape pipes in cell content
            cell_text = cell_text.replace("|", "\\|")
            cells.append(cell_text)
        if cells:
            rows.append(cells)

    if not rows:
        return ""

    # Determine column count
    max_cols = max(len(row) for row in rows)

    # Pad rows to have same number of columns
    for row in rows:
        while len(row) < max_cols:
            row.append("")

    # Build output
    lines = []
    for i, row in enumerate(rows):
        line = "| " + " | ".join(row) + " |"
        lines.append(line)

        # Add separator after first row (header)
        if i == 0:
            separator = "| " + " | ".join("-" * max(1, len(cell)) for cell in row) + " |"
            lines.append(separator)

    return "\n".join(lines)


def _normalize_text(text: str) -> str:
    """Normalize text content by collapsing whitespace.

    Args:
        text: Raw text content

    Returns:
        Normalized text with collapsed whitespace
    """
    # Replace multiple whitespace with single space
    text = re.sub(r"\s+", " ", text)
    return text.strip()
