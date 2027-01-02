"""Command-line interface for Mnemo.

Provides commands to manage the book library and MCP server:
- add: Add book files (.epub, .pdf) to the library
- remove: Remove a book by ID
- list: List all indexed books
- search: Search books for content
- serve: Start the MCP server for Claude
- migrate-cosine: Migrate ChromaDB from L2 to cosine distance
- backup: Archive the library (SQLite + ChromaDB) to a .tar.gz file
- restore: Restore a library from a .tar.gz backup archive
"""

from __future__ import annotations

import json
import shlex
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import httpx
import typer
from rich.console import Console
from rich.markup import escape
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table
from typer.core import TyperGroup

from mnemo import __version__

if TYPE_CHECKING:
    from mnemo.services.book_service import DuplicatePolicy, IntakeOutcome
    from mnemo.services.summary_service import SummaryView


def version_callback(value: bool) -> None:
    if value:
        print(f"mnemo {__version__}")
        raise typer.Exit()


class _LibraryGroup(TyperGroup):
    """Reports a library from a newer mnemo as an error, whichever command opened it."""

    def invoke(self, ctx: Any) -> Any:
        from mnemo.storage import SchemaTooNewError

        # Read first: invoking the subcommand consumes the arguments.
        json_output = "--json" in [*ctx._protected_args, *ctx.args]
        try:
            return super().invoke(ctx)
        except SchemaTooNewError as e:
            if json_output:
                _emit_error(str(e), json_output)
            else:
                err_console.print(f"[red]Error: {escape(str(e))}[/red]")
            raise typer.Exit(1) from e


app = typer.Typer(
    name="mnemo",
    cls=_LibraryGroup,
    help="Personal technical book library with semantic search via MCP",
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,
)

console = Console()
err_console = Console(stderr=True)


@app.command()
def add(
    paths: Annotated[
        list[Path],
        typer.Argument(
            help="Book file(s) to add (.epub, .pdf)",
            exists=False,  # We validate manually for better error messages
            readable=False,  # Avoid os.access() which fails on macOS TCC-protected dirs
        ),
    ],
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="Show detailed progress"),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Output as JSON"),
    ] = False,
    force: Annotated[
        bool,
        typer.Option("--force", "-f", help="Re-index without prompting if book exists"),
    ] = False,
    skip_existing: Annotated[
        bool,
        typer.Option(
            "--skip-existing",
            help="Skip books already indexed instead of prompting (for unattended batches); "
            "cannot be combined with --force",
        ),
    ] = False,
    collection: Annotated[
        str | None,
        typer.Option(
            "--collection",
            help=(
                "Tag these books with a collection name for grouping (e.g. 'ERCOT Nodal Protocols')"
            ),
        ),
    ] = None,
    force_metadata: Annotated[
        bool,
        typer.Option(
            "--force-metadata",
            help="Only when re-indexing a known book (--force, or confirming the "
            "re-index prompt): take title/authors from the file instead of "
            "keeping the library's (possibly hand-edited) values",
        ),
    ] = False,
) -> None:
    """Add book file(s) to the library.

    Parses the book, chunks content, generates embeddings, and stores
    everything for search. Supports .epub and .pdf files.
    """
    if force and skip_existing:
        # Directly contradictory for a duplicate, and guessing wrong means
        # re-embedding the whole library instead of skipping it.
        _emit_error("--force and --skip-existing are mutually exclusive.", json_output)
        raise typer.Exit(1)

    # A blocking y/N prompt stalls an unattended batch on the first duplicate,
    # so only ask for one when there is someone there to answer.
    interactive = console.is_terminal and not json_output
    policy: DuplicatePolicy = (
        "replace" if force else "skip" if (skip_existing or interactive) else "reject"
    )

    results = []

    for path in paths:
        outcome = _intake_with_spinner(path, policy, collection, json_output, force_metadata)

        if outcome.status == "already_indexed" and interactive and not skip_existing:
            assert outcome.book is not None
            if not typer.confirm(f"Book already indexed (id: {outcome.book.id}). Re-index?"):
                console.print("[yellow]Skipped[/yellow]")
                continue
            outcome = _intake_with_spinner(path, "replace", collection, json_output, force_metadata)

        if outcome.status == "rejected":
            extra = (
                {"existing_id": outcome.book.id}
                if outcome.reason in ("duplicate", "duplicate_content") and outcome.book
                else None
            )
            message = outcome.message
            if outcome.reason in ("duplicate", "duplicate_content"):
                message += " Use --force to re-index."
            _emit_error(message, json_output, extra)
            raise typer.Exit(1)

        assert outcome.book is not None
        results.append(_as_json(outcome))

        if not json_output:
            _print_outcome(outcome, path)

    if json_output:
        print(json.dumps(results))


def _intake_with_spinner(
    path: Path,
    policy: DuplicatePolicy,
    collection: str | None,
    json_output: bool,
    force_metadata: bool,
) -> IntakeOutcome:
    """Run one intake behind a transient spinner."""
    from mnemo.services.book_service import intake

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
        disable=json_output,
        transient=True,  # erase the spinner line so it can't outlive the run
    ) as progress:
        progress.add_task(description="Parsing and indexing...", total=None)
        return intake(
            path, on_duplicate=policy, collection=collection, force_metadata=force_metadata
        )


def _emit_error(message: str, json_output: bool, extra: dict[str, Any] | None = None) -> None:
    """Report a failure in whichever shape the caller asked for."""
    if json_output:
        print(json.dumps({"error": message, **(extra or {})}))
    else:
        console.print(f"[red]Error: {escape(message)}[/red]")


def _as_json(outcome: IntakeOutcome) -> dict[str, Any]:
    """One result object for `mnemo add --json`.

    `skipped` is kept alongside `status` because batch wrappers branch on it;
    `embed_error` is gone, since the same text now arrives as a note.
    """
    book = outcome.book
    assert book is not None, "a non-rejected outcome always carries its book"
    return {
        "id": book.id,
        "title": book.title,
        "authors": book.authors,
        "chunks": outcome.chunks,
        "embedded": outcome.embedded,
        "skipped": outcome.skipped,
        "status": outcome.status,
        "notes": [{"kind": n.kind, "message": n.message} for n in outcome.notes],
    }


def _print_outcome(outcome: IntakeOutcome, path: Path) -> None:
    """Render one intake outcome to the console."""
    book = outcome.book
    assert book is not None, "a non-rejected outcome always carries its book"
    if outcome.skipped:
        console.print(f"[yellow]Skipped (already indexed): {escape(book.id)}[/yellow]")
        return

    authors_str = ", ".join(book.authors) if book.authors else "Unknown"
    console.print(
        f"[green]Added:[/green] {escape(book.title)} by {escape(authors_str)} "
        f"({book.id}) - {outcome.chunks} chunks"
    )
    for note in outcome.notes:
        if note.kind == "embeddings_skipped":
            console.print(
                f"[yellow]Embeddings skipped:[/yellow] {escape(note.message)}\n"
                f"[yellow]Keyword search works now. Re-run "
                f"`mnemo add --force {escape(shlex.quote(str(path)))}` "
                f"to add semantic search.[/yellow]"
            )
        else:
            console.print(f"[yellow]Note:[/yellow] {escape(note.message)}")


def _vector_counts(book_ids: list[str]) -> dict[str, int]:
    """How many vectors each book has in ChromaDB.

    A count rather than a yes/no: embed_book writes in batches, so a run that
    dies partway leaves a book with some vectors but not all. Reporting the
    number keeps that visible instead of claiming the book is embedded.

    Opening the store creates an empty ChromaDB if none exists, so only call
    this when the caller has asked for embedding status.
    """
    from mnemo.vectors import VectorConfig, VectorStore

    store = VectorStore(VectorConfig())
    try:
        return {book_id: store.count(book_id) for book_id in book_ids}
    finally:
        store.close()


@app.command(name="list")
def list_books(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Output as JSON"),
    ] = False,
    check_embeddings: Annotated[
        bool,
        typer.Option(
            "--check-embeddings",
            help="Also report each book's vector count (loads ChromaDB, slower)",
        ),
    ] = False,
) -> None:
    """List all indexed books.

    Shows a table of books with their ID, title, and authors. With
    --check-embeddings, also shows how many vectors each book has; a book
    with none is keyword-searchable only.
    """
    from mnemo.storage import BookRepository, get_connection, init_db

    init_db()
    conn = get_connection()
    book_repo = BookRepository(conn)
    books = book_repo.list_all()
    conn.close()

    vectors: dict[str, int] = {}
    if check_embeddings and books:
        vectors = _vector_counts([book.id for book in books])

    if json_output:
        result = []
        for book in books:
            entry: dict[str, Any] = {
                "id": book.id,
                "title": book.title,
                "authors": book.authors,
            }
            if check_embeddings:
                entry["vectors"] = vectors.get(book.id, 0)
                entry["embedded"] = vectors.get(book.id, 0) > 0
            result.append(entry)
        print(json.dumps(result))
        return

    if not books:
        console.print("No books indexed")
        return

    table = Table(title="Indexed Books")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Title", style="green")
    table.add_column("Authors")
    if check_embeddings:
        table.add_column("Vectors", justify="right")

    for book in books:
        authors_str = ", ".join(book.authors) if book.authors else "Unknown"
        row = [book.id, escape(book.title), escape(authors_str)]
        if check_embeddings:
            count = vectors.get(book.id, 0)
            row.append(str(count) if count else "[yellow]none[/yellow]")
        table.add_row(*row)

    console.print(table)

    if check_embeddings:
        missing = sum(1 for book in books if not vectors.get(book.id, 0))
        if missing:
            console.print(
                f"[yellow]{missing} book(s) have no embeddings (keyword search only). "
                f"Set MNEMO_EMBED_BASE_URL/MNEMO_EMBED_API_KEY, then run `mnemo reindex`.[/yellow]"
            )


@app.command()
def export(
    output: Annotated[
        Path,
        typer.Argument(help="Output file path (one book path per line)"),
    ] = Path("book-paths.txt"),
) -> None:
    """Export file paths for all indexed books.

    Writes one path per line, suitable for re-importing with:
        mnemo add (cat book-paths.txt)

    DOCX books are left out, since mnemo can no longer add them.
    """
    from mnemo.parsing import is_docx
    from mnemo.storage import BookRepository, get_connection, init_db

    init_db()
    conn = get_connection()
    book_repo = BookRepository(conn)
    books = book_repo.list_all()
    conn.close()

    stored = [book.file_path for book in books if book.file_path]
    paths = [path for path in stored if not is_docx(path)]
    left_out = len(stored) - len(paths)

    if left_out:
        console.print(
            f"[yellow]Left out {left_out} DOCX book(s): mnemo can no longer add them.[/yellow]"
        )
    if not paths:
        console.print("[yellow]No books with file paths to export.[/yellow]")
        raise typer.Exit(1)

    output.write_text("\n".join(paths) + "\n")
    console.print(f"[green]Exported {len(paths)} paths to {escape(str(output))}[/green]")


@app.command()
def remove(
    book_id: Annotated[
        str,
        typer.Argument(help="6-character book ID to remove"),
    ],
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Output as JSON"),
    ] = False,
) -> None:
    """Remove a book from the library.

    Deletes the book, its chunks and vectors, and its saved summaries and
    reading positions.
    """
    from mnemo.ingest import remove_book
    from mnemo.storage import SummaryRepository, get_connection, init_db

    init_db()
    conn = get_connection()
    try:
        summary_count = SummaryRepository(conn).count_book_summaries(book_id)
    finally:
        conn.close()

    result = remove_book(book_id)

    if json_output:
        print(
            json.dumps({"removed": result, "book_id": book_id, "summaries_deleted": summary_count})
        )
        return

    if result:
        extra = f" ({summary_count} saved summaries deleted)" if summary_count else ""
        console.print(f"[green]Removed:[/green] {escape(book_id)}{extra}")
    else:
        console.print(f"[yellow]Book not found (already removed?): {escape(book_id)}[/yellow]")


@app.command()
def search(
    query: Annotated[
        str,
        typer.Argument(help="Search query"),
    ],
    limit: Annotated[
        int,
        typer.Option("--limit", "-n", help="Max results"),
    ] = 5,
    book: Annotated[
        str | None,
        typer.Option("--book", "-b", help="Filter by book ID"),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Output as JSON"),
    ] = False,
) -> None:
    """Search books for content.

    Returns results with book attribution and section paths.
    """
    from mnemo.search import SearchService

    service = SearchService()
    try:
        response = service.search(query, top_k=limit, book_id=book)
    except (ValueError, httpx.HTTPError) as e:
        # A configured endpoint that fails is a misconfiguration, not a reason
        # to quietly return worse results. Say so instead of a traceback.
        message = f"Semantic search failed: {e}"
        if json_output:
            print(json.dumps({"error": message}))
        else:
            console.print(f"[red]Error: {escape(message)}[/red]")
            console.print(
                "[yellow]Check MNEMO_EMBED_BASE_URL / MNEMO_EMBED_API_KEY, "
                "or unset them for keyword-only search.[/yellow]"
            )
        raise typer.Exit(1) from e

    results = response.results
    if json_output:
        output = [
            {
                "book_id": r.book_id,
                "book_title": r.book_title,
                "section_path": r.section_path,
                "content": r.content,
                "score": r.score,
            }
            for r in results
        ]
        print(json.dumps(output))
        return

    if response.empty_reason is not None:
        console.print(escape(response.empty_reason.message))
        return

    for r in results:
        section = " > ".join(r.section_path) if r.section_path else "No section"
        console.print(f"[bold]{escape(r.book_title)}[/bold] > {escape(section)}")
        console.print(r.content, highlight=False, markup=False)
        console.print()


@app.command()
def reindex(
    book: Annotated[
        list[str] | None,
        typer.Option("--book", "-b", help="Reindex only this book id (repeatable)"),
    ] = None,
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="Show per-book details"),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Output as JSON"),
    ] = False,
) -> None:
    """Re-index all books in the library, or only those named with --book.

    Re-parses books, re-chunks content, and regenerates embeddings for every
    book. Useful after upgrading mnemo's chunking or embedding pipeline.
    Books whose source files are missing are skipped, and so are DOCX books,
    which mnemo can no longer read; both stay in the library unchanged.
    """
    from mnemo.services.book_service import reindex as reindex_library
    from mnemo.storage import BookRepository, get_connection, init_db

    # Check if there are any books first
    init_db()
    conn = get_connection()
    book_repo = BookRepository(conn)
    books = book_repo.list_all()
    conn.close()

    book_ids = list(dict.fromkeys(book)) if book else None
    if not books and book_ids is None:
        if json_output:
            print(json.dumps({"results": [], "success": 0, "skipped": 0, "failed": 0}))
        else:
            console.print("No books to reindex")
        return

    if not json_output:
        count = len(book_ids) if book_ids is not None else len(books)
        console.print(f"Reindexing {count} book(s)...")

    preflight_error: str | None = None
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
        disable=json_output,
        transient=True,  # erase the spinner line so it can't outlive the run
    ) as progress:
        scope = "selected" if book_ids is not None else "all"
        progress.add_task(description=f"Reindexing {scope} books...", total=None)
        try:
            report = reindex_library(embed=True, book_ids=book_ids)
        except (ValueError, httpx.HTTPError) as e:
            # Only an unknown id or the embedding preflight escapes here (per-book
            # failures are results), so nothing has been touched. Report after
            # the spinner stops.
            preflight_error = str(e)

    if preflight_error is not None:
        if json_output:
            print(json.dumps({"error": preflight_error}))
        else:
            console.print(f"[red]Error: {escape(preflight_error)}[/red]")
            console.print("[yellow]No books were changed.[/yellow]")
        raise typer.Exit(1)

    if json_output:
        rows = [
            {
                "book_id": r.book_id,
                "title": r.title,
                "status": r.status,
                "chunks": r.chunks,
                "figures": r.figures,
                "stale_summaries": r.stale_summaries,
                "error": r.message or None,
            }
            for r in report.rows
        ]
        print(json.dumps({"results": rows, **report.counts}))
        return

    labels = {
        "success": "[green]OK[/green]",
        "partial": "[yellow]PARTIAL[/yellow]",
        "merged": "[yellow]MERGED[/yellow]",
        "skipped": "[yellow]SKIP[/yellow]",
        "failed": "[red]FAIL[/red]",
    }
    if verbose:
        for r in report.rows:
            detail = f"{r.chunks} chunks" if r.status in ("success", "partial") else ""
            if r.figures:
                detail += f", {r.figures} figures"
            if r.status == "partial":
                detail += ", no embeddings"
            if r.message:
                detail = f"{detail}: {r.message}" if detail else r.message
            console.print(
                f"  {labels[r.status]} {escape(r.title)} ({r.book_id}) - {escape(detail)}"
            )
    else:
        reasons = Counter(r.message for r in report.rows if r.status == "skipped")
        for reason, n in reasons.items():
            console.print(f"  {labels['skipped']} {n} book(s): {escape(reason)}")
    for r in report.rows:
        if r.stale_summaries:
            what = (
                "summary no longer matches"
                if r.stale_summaries == 1
                else "summaries no longer match"
            )
            console.print(
                f"  [yellow]{escape(r.title)} ({r.book_id}): {r.stale_summaries} "
                f"{what} the text[/yellow]"
            )

    colours = {"success": "green", "failed": "red"}
    console.print(
        ", ".join(
            f"[{colours.get(status, 'yellow')}]{text}[/{colours.get(status, 'yellow')}]"
            for status, text in report.summary()
        )
    )

    # partial was re-indexed without vectors; a wrapper script must not read it as success.
    if not report.ok:
        raise typer.Exit(1)


@app.command(name="migrate-cosine")
def migrate_cosine(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Output as JSON"),
    ] = False,
    chroma_path: Annotated[
        Path | None,
        typer.Option("--chroma-path", help="ChromaDB storage path override"),
    ] = None,
) -> None:
    """Migrate ChromaDB from L2 to cosine distance.

    Copies all vectors to a new collection with cosine distance metric.
    Existing embeddings are preserved (no re-embedding needed).
    Safe to run multiple times (idempotent).
    """
    import chromadb

    from mnemo.storage import get_connection, get_db_path
    from mnemo.vectors.config import VectorConfig
    from mnemo.vectors.migrate import migrate_to_cosine

    # Opened only to refuse a library from a newer mnemo.
    if get_db_path().exists():
        get_connection().close()

    try:
        # Resolve ChromaDB path
        config = VectorConfig(persist_path=chroma_path)
        persist_path = config.get_persist_path()
        client = chromadb.PersistentClient(path=str(persist_path))

        result = migrate_to_cosine(client, config.collection_name)

        if json_output:
            print(json.dumps(result))
            return

        if result.get("already_cosine"):
            console.print("[green]Already using cosine distance.[/green]")
        elif result["migrated"] == 0:
            console.print("[green]Empty collection recreated with cosine distance.[/green]")
        else:
            console.print(
                f"[green]Migrated {result['migrated']} vectors to cosine distance.[/green]"
            )

    except RuntimeError as e:
        if json_output:
            print(json.dumps({"error": str(e)}))
        else:
            console.print(f"[red]Migration failed: {escape(str(e))}[/red]")
        raise typer.Exit(1) from e
    except Exception as e:
        if json_output:
            print(json.dumps({"error": str(e)}))
        else:
            console.print(f"[red]Error: {escape(str(e))}[/red]")
        raise typer.Exit(1) from e


@app.command()
def backup(
    output: Annotated[
        Path | None,
        typer.Argument(help="Output archive path (default: mnemo-backup-TIMESTAMP.tar.gz)"),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Output as JSON"),
    ] = False,
) -> None:
    """Back up the library to a .tar.gz archive.

    Creates a portable archive containing the SQLite database and all
    ChromaDB vectors. Use 'mnemo restore' to recreate the library from
    the archive.
    """
    import chromadb

    from mnemo.backup import create_backup
    from mnemo.storage import get_db_path, init_db
    from mnemo.vectors.config import VectorConfig

    # Resolve output path
    if output is None:
        from datetime import datetime

        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        output = Path(f"mnemo-backup-{timestamp}.tar.gz")

    init_db()
    db_path = get_db_path()
    config = VectorConfig()
    chroma_client = chromadb.PersistentClient(path=str(config.get_persist_path()))

    try:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
            disable=json_output,
            transient=True,  # erase the spinner line so it can't outlive the run
        ) as progress:
            progress.add_task(description="Creating backup...", total=None)
            manifest = create_backup(
                db_path, chroma_client, output, collection_name=config.collection_name
            )

        if json_output:
            print(json.dumps({**manifest, "archive_path": str(output)}))
        else:
            console.print(
                f"[green]Backup created:[/green] {escape(str(output))}\n"
                f"  Books: {manifest['book_count']}, "
                f"Vectors: {manifest['vector_count']}, "
                f"Schema: v{manifest['schema_version']}"
            )

    except Exception as e:
        if json_output:
            print(json.dumps({"error": str(e)}))
        else:
            console.print(f"[red]Backup failed: {escape(str(e))}[/red]")
        raise typer.Exit(1) from e


@app.command()
def restore(
    archive: Annotated[
        Path,
        typer.Argument(help="Path to the .tar.gz backup archive"),
    ],
    force: Annotated[
        bool,
        typer.Option("--force", "-f", help="Overwrite existing data"),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Output as JSON"),
    ] = False,
) -> None:
    """Restore a library from a .tar.gz backup archive.

    Recreates the SQLite database and ChromaDB vector collection from
    a backup created with 'mnemo backup'. Use --force to overwrite an
    existing library. The backup is checked first, so a damaged one leaves
    the existing library as it was.
    """
    import chromadb

    from mnemo.backup import VectorRestoreError, restore_backup
    from mnemo.storage import get_db_path
    from mnemo.vectors.config import VectorConfig

    db_path = get_db_path()
    config = VectorConfig()

    try:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
            disable=json_output,
            transient=True,  # erase the spinner line so it can't outlive the run
        ) as progress:
            progress.add_task(description="Restoring backup...", total=None)
            manifest = restore_backup(
                archive,
                db_path,
                lambda: chromadb.PersistentClient(path=str(config.get_persist_path())),
                force=force,
                collection_name=config.collection_name,
            )

        if json_output:
            print(json.dumps({**manifest, "archive_path": str(archive)}))
        else:
            console.print(
                f"[green]Restore complete:[/green] {escape(str(archive))}\n"
                f"  Books: {manifest.get('book_count', '?')}, "
                f"Vectors: {manifest.get('vector_count', '?')}, "
                f"Schema: v{manifest.get('schema_version', '?')}\n"
                "Restart any running `mnemo serve`, which still has the old vectors."
            )
            for note in manifest.get("notes", []):
                console.print(f"[yellow]{escape(note)}[/yellow]")

    except FileExistsError as e:
        if json_output:
            print(json.dumps({"error": str(e)}))
        else:
            console.print(f"[red]Error: {escape(str(e))}[/red]")
            console.print("[yellow]Use --force to overwrite existing data.[/yellow]")
        raise typer.Exit(1) from e
    except VectorRestoreError as e:
        if json_output:
            _emit_error(str(e), True, {"books_restored": True, "vectors_restored": False})
        else:
            console.print(f"[red]Restore incomplete: {escape(str(e))}[/red]")
        raise typer.Exit(1) from e
    except (ValueError, Exception) as e:
        if json_output:
            print(json.dumps({"error": str(e)}))
        else:
            console.print(f"[red]Restore failed: {escape(str(e))}[/red]")
        raise typer.Exit(1) from e


summary_app = typer.Typer(help="Stored book summaries", no_args_is_help=True)
app.add_typer(summary_app, name="summary")

_KINDS = ("fiction", "nonfiction", "reference")


def _recap_view(book_id: str, kind: str, depth: int, through: int | None) -> SummaryView:
    """Build the recap view, exiting 1 on bad input or an uncertain fiction position."""
    from typing import cast

    from mnemo.models import SummaryKind
    from mnemo.services.summary_service import build_view
    from mnemo.storage import BookRepository, ChunkRepository, get_connection, init_db
    from mnemo.storage.summaries import SummaryRepository

    if kind not in _KINDS:
        err_console.print(f"[red]Invalid kind:[/red] {escape(kind)} (use {', '.join(_KINDS)})")
        raise typer.Exit(1)
    init_db()
    conn = get_connection()
    try:
        view = build_view(
            book_id,
            cast(SummaryKind, kind),
            depth=depth,
            through=through,
            book_repo=BookRepository(conn),
            chunk_repo=ChunkRepository(conn),
            summary_repo=SummaryRepository(conn),
        )
    except (LookupError, ValueError) as e:
        err_console.print(f"[red]Error:[/red] {escape(str(e))}")
        raise typer.Exit(1) from e
    finally:
        conn.close()
    p = view.position
    if kind == "fiction" and through is None and p is not None and p.uncertain:
        where = " > ".join(p.section_path) or "unknown"
        err_console.print(
            f"[red]Position uncertain (outline changed):[/red] {escape(where)}. "
            "Pass --through or set the reading position."
        )
        raise typer.Exit(1)
    return view


def _recap_text(book_id: str, kind: str, depth: int, through: int | None) -> str:
    from mnemo.services.summary_service import render_recap

    return render_recap(_recap_view(book_id, kind, depth, through))


@summary_app.command("show")
def summary_show(
    book_id: Annotated[str, typer.Argument(help="6-character book ID")],
    kind: Annotated[str, typer.Option("--kind", help="fiction, nonfiction or reference")],
    through: Annotated[int | None, typer.Option(help="Recap through this chunk sequence")] = None,
    depth: Annotated[int, typer.Option(help="Section depth for coverage units")] = 1,
) -> None:
    """Print the stored recap for a book."""
    # Plain print: the recap is markdown and "[" must not be parsed as Rich markup.
    print(_recap_text(book_id, kind, depth, through))


@summary_app.command("export")
def summary_export(
    book_id: Annotated[str, typer.Argument(help="6-character book ID")],
    kind: Annotated[str, typer.Option("--kind", help="fiction, nonfiction or reference")],
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Write to PATH instead of stdout; .epub writes EPUB"),
    ] = None,
    through: Annotated[int | None, typer.Option(help="Recap through this chunk sequence")] = None,
) -> None:
    """Export the stored recap as markdown, or as EPUB when PATH ends in .epub."""
    if output is not None and output.suffix.lower() == ".epub":
        from mnemo.services.summary_epub import write_epub

        view = _recap_view(book_id, kind, 1, through)
        try:
            write_epub(view, output)
        except (ValueError, OSError) as e:
            err_console.print(f"[red]Error:[/red] {escape(str(e))}")
            raise typer.Exit(1) from e
        console.print(f"[green]Wrote:[/green] {escape(str(output))}")
        return
    text = _recap_text(book_id, kind, 1, through)
    if output is None:
        print(text)
        return
    output.write_text(text + "\n", encoding="utf-8")
    console.print(f"[green]Wrote:[/green] {escape(str(output))}")


@app.command()
def reading(
    json_output: Annotated[bool, typer.Option("--json", help="Output as JSON")] = False,
) -> None:
    """Show reading positions and reference maps across the library."""
    from mnemo.services.summary_service import reading_list
    from mnemo.storage import BookRepository, ChunkRepository, get_connection, init_db
    from mnemo.storage.summaries import SummaryRepository

    init_db()
    conn = get_connection()
    try:
        rows = reading_list(
            book_repo=BookRepository(conn),
            chunk_repo=ChunkRepository(conn),
            summary_repo=SummaryRepository(conn),
        )
    finally:
        conn.close()

    if json_output:
        print(
            json.dumps([{**asdict(r), "last_activity": r.last_activity.isoformat()} for r in rows])
        )
        return

    if not rows:
        console.print("[dim]Nothing in progress.[/dim]")
        return
    table = Table()
    for col in ("Book", "Kind", "At", "Percent", "Summaries", "Last activity"):
        table.add_column(col)
    for r in rows:
        pct = f"{r.percent:.0%}" if r.percent is not None else "-"
        table.add_row(
            f"{escape(r.title)} ({r.book_id})",
            r.kind,
            escape(r.label),
            pct,
            ", ".join(r.summarized_kinds) or "-",
            r.last_activity.strftime("%Y-%m-%d %H:%M"),
        )
    console.print(table)


@app.command()
def serve(
    http: Annotated[
        bool,
        typer.Option("--http", help="Serve over HTTP instead of STDIO (needs MNEMO_AUTH_TOKEN)"),
    ] = False,
    host: Annotated[
        str | None, typer.Option(help="HTTP bind address [env MNEMO_HTTP_HOST; default 127.0.0.1]")
    ] = None,
    port: Annotated[
        int | None, typer.Option(help="HTTP port [env MNEMO_HTTP_PORT; default 8765]")
    ] = None,
) -> None:
    """Start the MCP server for Claude.

    Runs over STDIO by default, or over HTTP with --http for clients on other
    machines. Blocks until interrupted.
    """
    from mnemo.mcp import server  # importing server registers the tool modules

    if not http:
        if host is not None or port is not None:
            err_console.print("[red]--host and --port need --http.[/red]")
            raise typer.Exit(2)
        server.run()
        return

    from mnemo.mcp.http import HttpConfigError, load_http_settings

    try:
        settings = load_http_settings(host=host, port=port)
    except HttpConfigError as e:
        err_console.print(f"[red]{escape(str(e))}[/red]")
        raise typer.Exit(2) from e
    server.run(settings)


@app.callback()
def app_callback(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            help="Show version and exit",
            callback=version_callback,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Personal technical book library with semantic search via MCP."""


def main() -> None:
    """Entry point for the CLI."""
    app()


if __name__ == "__main__":
    main()
