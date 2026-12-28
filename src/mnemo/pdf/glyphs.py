"""Recover symbol-font glyphs that pdfminer leaves as (cid:N) or reads as another character."""

from __future__ import annotations

import logging
import re
import weakref
from collections.abc import Mapping
from typing import Any

from pdfminer.cmapdb import UnicodeMap
from pdfminer.converter import PDFPageAggregator
from pdfminer.encodingdb import name2unicode
from pdfminer.layout import LAParams
from pdfminer.pdffont import PDFFont, PDFSimpleFont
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
    "H11601": "∼",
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

# Fonts whose glyphs are named for the key that types them. Only glyphs seen in print are
# listed; any other key keeps its own reading.
KEYED_GLYPHS: dict[str, dict[str, str]] = {
    "MathematicalPiOneOblique": {
        "a": "α",
        "b": "β",
        "c": "ψ",
        "f": "ϕ",
        "m": "μ",
        "r": "ρ",
        "u": "θ",
        "v": "ω",
        "z": "ζ",
    },
    "ProgressivePi": {
        "!": "–",  # single chemical bond
        '"': "=",  # double chemical bond
        "#": "≡",
        "&": "|",
        ":": "→",
        "M": "⇆",
        "N": "⇄",
        "b": "↓",
        "c": "↑",
        "p": "↓",
        "q": "↑",
        "s": "|",
    },
    "Times-PhoneticIPA": {"gcursive": "g"},
}

# Codes of the standard Symbol font that pdfminer, reading it as Latin text, can't decode.
_SYMBOL_CODES = {176: "°"}

# Math Pi's own glyph names; a name such as "Delta" or "space" reads correctly already.
_NUMBERED_NAME = re.compile(r"H\d+")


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
        elif isinstance(item, PSLiteral):
            # pdfminer leaves a name it can't decode as bytes; it still takes up its code.
            if isinstance(item.name, str):
                names[code] = item.name
            code += 1
    return names


def glyph_fixes(
    base_font: str, names: Mapping[int, str], encoding: Mapping[int, str]
) -> dict[int, str]:
    """Code -> character wherever the glyph's identity should overrule the font's own maps."""
    fixes: dict[int, str] = {}
    if is_math_pi(base_font):
        for code, name in names.items():
            if _NUMBERED_NAME.fullmatch(name):
                fixes[code] = MATH_PI_GLYPHS.get(name, "")
                if not fixes[code]:
                    logger.debug("no character for Mathematical Pi glyph %r", name)
    keyed = KEYED_GLYPHS.get(base_font.rpartition("+")[2], {})
    for code in names.keys() | encoding.keys() if keyed else ():
        # A subset may leave its codes unnamed, so fall back to the key the code types.
        named = names.get(code)
        key = encoding.get(code, "") if named is None else _typed_key(named)
        char = keyed.get(named or "") or keyed.get(key)
        if char:
            fixes[code] = char
    return fixes


def _typed_key(name: str) -> str:
    """The character a standard glyph name stands for ("colon" is ":"), or "" for any other."""
    try:
        return name2unicode(name)
    except (KeyError, ValueError):
        return ""


class GlyphNameResourceManager(PDFResourceManager):
    """Corrects each font's character map from its glyph names, and remembers its base name."""

    def __init__(self, caching: bool = True) -> None:
        super().__init__(caching=caching)
        # Weak, so an uncached font (no objid, or caching off) isn't pinned for the whole parse.
        self._base_fonts: weakref.WeakKeyDictionary[PDFFont, str] = weakref.WeakKeyDictionary()

    def get_font(self, objid: object, spec: Mapping[str, object]) -> PDFFont:
        font = super().get_font(objid, spec)
        if font not in self._base_fonts:
            base = resolve1(spec.get("BaseFont"))
            base_font = str(base.name) if isinstance(base, PSLiteral) else ""
            self._base_fonts[font] = base_font
            if isinstance(font, PDFSimpleFont):
                self._correct(font, base_font, spec)
        return font

    @staticmethod
    def _correct(font: PDFSimpleFont, base_font: str, spec: Mapping[str, object]) -> None:
        fixes = glyph_fixes(base_font, glyph_names(spec), font.cid2unicode)
        if not fixes:
            return
        # pdfminer reads ToUnicode first. Some of these fonts carry one that says "5" for "=".
        corrected = UnicodeMap()
        if font.unicode_map:
            corrected.cid2unichr.update(font.unicode_map.cid2unichr)
        corrected.cid2unichr.update(fixes)
        font.unicode_map = corrected

    def base_font(self, font: PDFFont) -> str:
        return self._base_fonts.get(font, "")


class GlyphAwareAggregator(PDFPageAggregator):
    def __init__(self, rsrcmgr: GlyphNameResourceManager, laparams: LAParams) -> None:
        super().__init__(rsrcmgr, laparams=laparams)
        self._glyph_rsrcmgr = rsrcmgr

    def handle_undefined_char(self, font: PDFFont, cid: int) -> str:
        # A Math Pi code with no glyph name can't be identified, so it is dropped.
        base_font = self._glyph_rsrcmgr.base_font(font)
        if is_math_pi(base_font):
            logger.debug("dropped unnamed Mathematical Pi code %d", cid)
            return ""
        symbol = isinstance(font, PDFSimpleFont) and base_font.rpartition("+")[2] == "Symbol"
        if symbol and cid in _SYMBOL_CODES:
            return _SYMBOL_CODES[cid]
        return super().handle_undefined_char(font, cid)
