"""Text written into a figure's chunk."""

from __future__ import annotations


def placeholder_text(label: str, caption: str) -> str:
    """The chunk text of a figure nobody has transcribed yet."""
    text = f"{label} [figure, not yet transcribed]"
    return f"{text} {caption}" if caption else text
