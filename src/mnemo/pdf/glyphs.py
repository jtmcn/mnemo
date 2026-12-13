"""Recover Adobe Mathematical Pi glyphs that pdfminer leaves as (cid:N)."""

from __future__ import annotations

import logging
import weakref
from collections.abc import Mapping
from typing import Any

from pdfminer.converter import PDFPageAggregator
from pdfminer.layout import LAParams
from pdfminer.pdffont import PDFFont
from pdfminer.pdfinterp import PDFResourceManager
from pdfminer.pdftypes import resolve1
from pdfminer.psparser import PSLiteral

logger = logging.getLogger(__name__)

# Keyed by glyph name alone: names are shared across the Pi font family.
MATH_PI_GLYPHS: dict[str, str] = {
    # Operators and relations
    "H11001": "+",
    "H11002": "−",
    "H11003": "×",
    "H11005": "=",
    "H11006": "±",
    "H11008": "∝",
    "H11009": "∞",
    "H11011": "∼",
    "H11012": "≏",
    "H11013": "≡",
    "H11015": "≈",
    "H11021": "<",
    "H11022": ">",
    "H11032": "′",
    "H11034": "°",
    "H11080": "⋅",
    "H11088": "⩽",
    "H11128": "∂",
    "H11229": "≃",
    "H11349": "≤",
    "H11350": "≥",
    "H11351": "≲",
    "H11407": "≳",
    "H11543": "°",
    "H11546": "−",
    "H11554": "⋅",
    "H11612": "∇",
    "H17006": "▽",
    "H17018": "⊙",
    "H17053": "⊕",
    "H33360": "≈",
    "H5129": "ℓ",
    "H5133": "ℓ",
    # Greek capitals
    "H9001": "Α",
    "H9003": "Γ",
    "H9004": "Δ",
    "H9005": "Ε",
    "H9007": "Η",
    "H9009": "Ι",
    "H9011": "Λ",
    "H9012": "Μ",
    "H9013": "Ν",
    "H9015": "Ο",
    "H9018": "Σ",
    "H9019": "Τ",
    "H9021": "Φ",
    "H9023": "Ψ",
    "H9024": "Ω",
    # Greek lowercase
    "H9251": "α",
    "H9252": "β",
    "H9253": "γ",
    "H9254": "δ",
    "H9255": "ε",
    "H9256": "ζ",
    "H9257": "η",
    "H9258": "θ",
    "H9260": "κ",
    "H9261": "λ",
    "H9262": "μ",
    "H9263": "ν",
    "H9266": "π",
    "H9267": "ρ",
    "H9268": "σ",
    "H9270": "τ",
    "H9271": "υ",
    "H9273": "χ",
    "H9274": "ψ",
    "H9275": "ω",
    "H9278": "ϕ",
    "H9280": "ϵ",
    # Large operators and delimiters
    "H20841": "|",
    "H20855": "⟨",
    "H20856": "⟩",
    "H20858": "∑",
    "H20862": "/",
    "H20885": "∫",
    "H20886": "∮",
    "H20898": "(",
    "H20899": ")",
    "H20900": "[",
    "H20901": "]",
    "H20902": "{",
    "H20903": "}",
    "H20907": "/",
    "H20908": "⟨",
    "H20909": "⟩",
}


def is_math_pi(base_font: str) -> bool:
    return "MathematicalPi" in base_font


def glyph_names(spec: Mapping[str, Any]) -> dict[int, str]:
    """Code -> glyph name from a font dict's /Encoding /Differences; {} when absent."""
    encoding = resolve1(spec.get("Encoding"))
    if not isinstance(encoding, Mapping):
        return {}
    differences = resolve1(encoding.get("Differences"))
    if not isinstance(differences, list):
        return {}
    names: dict[int, str] = {}
    code = 0
    for item in differences:
        item = resolve1(item)
        if isinstance(item, int):
            code = item
        elif isinstance(item, PSLiteral) and isinstance(item.name, str):
            names[code] = item.name
            code += 1
    return names


class GlyphNameResourceManager(PDFResourceManager):
    """Remembers each font's base name and /Differences, which pdfminer discards."""

    def __init__(self, caching: bool = True) -> None:
        super().__init__(caching=caching)
        # Weak, so an uncached font (no objid, or caching off) isn't pinned for the whole parse.
        self._glyphs: weakref.WeakKeyDictionary[PDFFont, tuple[str, dict[int, str]]] = (
            weakref.WeakKeyDictionary()
        )

    def get_font(self, objid: object, spec: Mapping[str, object]) -> PDFFont:
        font = super().get_font(objid, spec)
        if font not in self._glyphs:
            base = resolve1(spec.get("BaseFont"))
            base_name = base.name if isinstance(base, PSLiteral) else ""
            self._glyphs[font] = (str(base_name), glyph_names(spec))
        return font

    def names_for(self, font: PDFFont) -> tuple[str, dict[int, str]]:
        return self._glyphs.get(font, ("", {}))


class GlyphAwareAggregator(PDFPageAggregator):
    def __init__(self, rsrcmgr: GlyphNameResourceManager, laparams: LAParams) -> None:
        super().__init__(rsrcmgr, laparams=laparams)
        self._glyph_rsrcmgr = rsrcmgr

    def handle_undefined_char(self, font: PDFFont, cid: int) -> str:
        base_font, names = self._glyph_rsrcmgr.names_for(font)
        if not is_math_pi(base_font):
            return super().handle_undefined_char(font, cid)
        name = names.get(cid, "")
        char = MATH_PI_GLYPHS.get(name, "")
        if not char:
            logger.debug("dropped Mathematical Pi glyph %r (code %d)", name, cid)
        return char
