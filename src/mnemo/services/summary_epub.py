"""Render a `SummaryView` as an EPUB: overview, one chapter per summary, then notes."""

from __future__ import annotations

from html import escape
from pathlib import Path

from ebooklib import epub
from markdown_it import MarkdownIt

from mnemo.services.summary_service import SummaryView, recap_notes

_CSS = """\
body { font-family: serif; line-height: 1.5; }
h1, h2 { font-family: sans-serif; }
.stale { color: #888; font-size: 0.8em; font-weight: normal; }
"""

# Raw HTML off: summaries are agent-written markdown, and stray tags would break XHTML.
_md = MarkdownIt("commonmark", {"html": False, "xhtmlOut": True}).enable("table")


def _chapter(name: str, title: str, body_md: str, *, stale: bool = False) -> epub.EpubHtml:
    note = ' <span class="stale">possibly stale</span>' if stale else ""
    page = epub.EpubHtml(title=title, file_name=f"{name}.xhtml", lang="en")
    page.content = f"<h2>{escape(title)}{note}</h2>\n{_md.render(body_md)}"
    page.add_link(href="style.css", rel="stylesheet", type="text/css")
    return page


def build_epub(view: SummaryView) -> epub.EpubBook:
    book = epub.EpubBook()
    # Stable id, so a reader replaces an earlier export of the same recap.
    book.set_identifier(f"mnemo-recap-{view.book.id}-{view.kind}")
    book.set_title(f"{view.book.title} — {view.kind} recap")
    book.set_language("en")
    for author in view.book.authors:
        book.add_author(author)
    book.add_item(epub.EpubItem(file_name="style.css", media_type="text/css", content=_CSS))

    chapters: list[epub.EpubHtml] = []
    if view.overview is not None:
        chapters.append(
            _chapter("overview", "Overview", view.overview.content, stale=view.overview_stale)
        )
    for i, e in enumerate(x for x in view.entries if not x.summary.skipped):
        chapters.append(_chapter(f"s{i:04d}", e.summary.label, e.summary.content, stale=e.stale))
    if not chapters:
        raise ValueError(f"No summaries stored for {view.book.id} ({view.kind})")
    notes = recap_notes(view)
    if notes:
        chapters.append(_chapter("notes", "Coverage notes", "\n\n".join(notes)))

    for c in chapters:
        book.add_item(c)
    book.toc = chapters
    book.spine = ["nav", *chapters]
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    return book


def write_epub(view: SummaryView, path: Path) -> None:
    epub.write_epub(str(path), build_epub(view))
