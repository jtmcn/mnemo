"""Tests for superscript and subscript handling in EPUB extraction."""

from __future__ import annotations

from pathlib import Path

from bs4 import BeautifulSoup, Tag

from mnemo.epub import EPUBParser
from mnemo.epub._scripts import inline_scripts, script_classes
from tests.fixtures.epub_factory import create_epub_from_toc

CSS = ".up {vertical-align: super} .dn {Vertical-Align:Sub} .lnk:link {vertical-align: super}"


def _text(tmp_path: Path, body: str, css: str | None = CSS) -> str:
    epub = create_epub_from_toc(
        tmp_path / "s.epub", {"ch1.xhtml": body}, [("Ch 1", "ch1.xhtml", [])], stylesheet=css
    )
    return "\n".join(b.content for b in EPUBParser().parse(epub)[1])


def test_script_classes_simple_selectors_only() -> None:
    css = (
        ".a, .b {vertical-align: super} .c .d {vertical-align: super} "
        ".e:link {vertical-align: super} .f {vertical-align:sub}"
    )
    assert script_classes([css]) == {"a": "^", "b": "^", "f": "_"}


def test_sup_tag(tmp_path: Path) -> None:
    assert "O(2^n) time." in _text(tmp_path, "<p>Fibonacci is O(2<sup>n</sup>) time.</p>")


def test_css_class_superscript(tmp_path: Path) -> None:
    body = '<p><span>O(2</span><span class="up">n</span><span>) </span>time</p>'
    assert "O(2^n) time" in _text(tmp_path, body)


def test_css_class_in_table_cell(tmp_path: Path) -> None:
    body = (
        "<table><tr><th>F</th></tr><tr><td>"
        '<span>O(2</span><span class="up">n</span><span>) </span>time'
        "</td></tr></table>"
    )
    assert "| O(2^n) time |" in _text(tmp_path, body)


def test_subscript(tmp_path: Path) -> None:
    assert "log_2 n" in _text(tmp_path, '<p>log<span class="dn">2</span> n</p>')


def test_multi_char_wrapped(tmp_path: Path) -> None:
    assert "n^(i+1)" in _text(tmp_path, "<p>n<sup>i+1</sup></p>")


def test_inline_style(tmp_path: Path) -> None:
    body = '<p>x<span style="vertical-align: super">2</span></p>'
    assert "x^2" in _text(tmp_path, body, css=None)


def test_pseudo_class_ignored(tmp_path: Path) -> None:
    assert "^" not in _text(tmp_path, '<p>see <span class="lnk">here</span></p>')


def test_footnote_reference_untouched(tmp_path: Path) -> None:
    out = _text(tmp_path, '<p>Claim<sup><a href="#fn1">1</a></sup>.</p>')
    assert "^" not in out
    assert "1" in out


def test_space_after_script_kept(tmp_path: Path) -> None:
    assert "x^2 + y" in _text(tmp_path, "<p>x<sup>2</sup> + y</p>")


def test_script_does_not_cross_blocks(tmp_path: Path) -> None:
    out = _text(tmp_path, "<p>End</p><p><sup>2</sup>Start</p>")
    assert "End^" not in out
    assert "^2Start" in out


def test_code_block_untouched(tmp_path: Path) -> None:
    out = _text(tmp_path, "<pre><code>let a = b<sup>2</sup>;</code></pre>")
    assert "^" not in out


def test_heading_untouched(tmp_path: Path) -> None:
    epub = create_epub_from_toc(
        tmp_path / "h.epub",
        {"ch1.xhtml": "<h1>Ch 1</h1><h2>O(n<sup>2</sup>) sorts</h2><p>x</p>"},
        [("Ch 1", "ch1.xhtml", [])],
        stylesheet=CSS,
    )
    paths = {tuple(b.section_path) for b in EPUBParser().parse(epub)[1]}
    assert not any("^" in part for path in paths for part in path)


def test_punctuation_only_script_untouched(tmp_path: Path) -> None:
    body = (
        '<p>thoughts,<sup><a href="#n2">2</a></sup><sup>,</sup>'
        '<sup><a href="#n3">3</a></sup> and more</p>'
    )
    assert "^" not in _text(tmp_path, body)


def test_footnote_link_around_sup_untouched(tmp_path: Path) -> None:
    out = _text(tmp_path, '<p>Claim<a href="#fn1"><sup>1</sup></a>. Next</p>')
    assert "^" not in out
    assert "1" in out


def test_sup_inside_longer_link_rewritten(tmp_path: Path) -> None:
    assert "x^2" in _text(tmp_path, '<p><a href="#s">see x<sup>2</sup></a></p>')


def _body(html: str) -> Tag:
    body = BeautifulSoup(f"<body>{html}</body>", "html.parser").body
    assert body is not None
    return body


def test_glue_stops_at_heading() -> None:
    body = _body("<div><h2>Title</h2><sup>1</sup>text</div>")
    inline_scripts(body, {})
    h2 = body.find("h2")
    assert h2 is not None and h2.get_text() == "Title"
    assert "^1text" in body.get_text()


def test_glue_stops_at_code_block() -> None:
    body = _body("<div>x<sup>2</sup><pre><code>let a = 1;</code></pre></div>")
    inline_scripts(body, {})
    pre = body.find("pre")
    assert pre is not None and pre.get_text() == "let a = 1;"
    assert "x^2" in body.get_text()


def test_glue_stops_at_line_break() -> None:
    body = _body("<p>line<br/><sup>2</sup>next</p>")
    inline_scripts(body, {})
    # get_text() renders <br> as nothing, so check the strings either side of it.
    assert list(body.strings) == ["line", "^2next"]


def test_block_with_script_style_is_not_a_script() -> None:
    body = _body('<table><tr><td>a</td><td style="vertical-align: sub">b</td></tr></table>')
    inline_scripts(body, {})
    assert [td.get_text() for td in body.find_all("td")] == ["a", "b"]


def test_sub_then_sup_stay_siblings(tmp_path: Path) -> None:
    assert "σ_i^2 here" in _text(tmp_path, "<p>Var σ<sub>i</sub><sup>2</sup> here</p>")


def test_sup_then_sub_stay_siblings(tmp_path: Path) -> None:
    assert "x^2_i," in _text(tmp_path, "<p>so x<sup>2</sup><sub>i</sub>, then</p>")


def test_adjacent_sups_stay_flat(tmp_path: Path) -> None:
    assert "a^b^c" in _text(tmp_path, "<p>so a<sup>b</sup><sup>c</sup> then</p>")


def test_nested_sup_keeps_nesting(tmp_path: Path) -> None:
    assert "x^(a^b)" in _text(tmp_path, "<p>so x<sup>a<sup>b</sup></sup> then</p>")


def test_footnote_after_exponent_not_glued(tmp_path: Path) -> None:
    out = _text(tmp_path, '<p>E = mc<sup>2</sup><sup><a href="#f4">4</a></sup> holds</p>')
    assert "mc^2" in out
    assert "mc^24" not in out
