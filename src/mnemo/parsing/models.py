"""Shared data models for document parsing across all formats."""

from __future__ import annotations

from dataclasses import dataclass, field

from mnemo.models import ContentType


@dataclass(frozen=True)
class FigureImage:
    """A raster figure pulled from a document, with its label and caption."""

    href: str
    data: bytes
    media_type: str
    width: int
    height: int
    label: str
    caption: str


@dataclass
class ContentBlock:
    """Intermediate representation of parsed document content.

    Represents a single block of content extracted from a document,
    with metadata about its type, location, and source. Format-agnostic.

    Attributes:
        content: The text content of the block
        content_type: Classification of the content (TEXT, CODE, etc.)
        section_path: Hierarchical path to this content (e.g., ["Chapter 1", "Section 1.1"])
        language: Programming language for code blocks (e.g., "python")
        source_file: Source identifier (EPUB item href, page number, etc.)
        figure: The image behind a FIGURE or NOTATION block, if any
    """

    content: str
    content_type: ContentType = ContentType.TEXT
    section_path: list[str] = field(default_factory=list)
    language: str | None = None
    source_file: str = ""
    figure: FigureImage | None = None
