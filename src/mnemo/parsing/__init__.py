"""Format-agnostic document parsing for Mnemo.

Routes to format-specific parsers (EPUB, PDF) and provides shared types.
"""

from mnemo.parsing.dispatch import (
    DOCX_ENDED,
    DOCX_REJECTED,
    SUPPORTED_FORMATS,
    hash_file,
    is_docx,
    parse_book,
)
from mnemo.parsing.models import ContentBlock

__all__ = [
    "DOCX_ENDED",
    "DOCX_REJECTED",
    "SUPPORTED_FORMATS",
    "ContentBlock",
    "hash_file",
    "is_docx",
    "parse_book",
]
