"""Persistence for section summaries, book overviews and reading progress.

Rows are append-only; the latest row per logical key wins. Summaries point at
chunk sequence ranges, never chunk ids, so they survive reindexing.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

from mnemo.models import SummaryKind

_TABLES = ("section_summaries", "book_overviews", "reading_progress")

# Partition key that identifies "the same logical row" in each table.
_KEYS = {
    "section_summaries": "book_id, kind, start_sequence, end_sequence",
    "book_overviews": "book_id, kind, through_sequence",
    "reading_progress": "book_id, kind",
}


@dataclass(frozen=True)
class SectionSummary:
    id: str
    book_id: str
    kind: SummaryKind
    section_path: tuple[str, ...]
    label: str
    start_sequence: int
    end_sequence: int
    content_fingerprint: str
    content: str
    created_at: datetime

    @property
    def skipped(self) -> bool:
        """Deliberately not summarized (front matter, a contents list): empty content."""
        return self.content == ""


@dataclass(frozen=True)
class BookOverview:
    id: str
    book_id: str
    kind: SummaryKind
    through_sequence: int
    through_fingerprint: str
    content: str
    created_at: datetime


@dataclass(frozen=True)
class ReadingPosition:
    id: str
    book_id: str
    kind: SummaryKind
    section_path: tuple[str, ...]
    through_sequence: int
    created_at: datetime
    # SHA-256 of chunk `through_sequence` when saved; '' when unknown.
    through_fingerprint: str = ""


def new_section_summary(
    *,
    book_id: str,
    kind: SummaryKind,
    section_path: tuple[str, ...],
    label: str,
    start_sequence: int,
    end_sequence: int,
    content_fingerprint: str,
    content: str,
) -> SectionSummary:
    return SectionSummary(
        uuid4().hex,
        book_id,
        kind,
        section_path,
        label,
        start_sequence,
        end_sequence,
        content_fingerprint,
        content,
        datetime.now(UTC),
    )


def new_overview(
    *,
    book_id: str,
    kind: SummaryKind,
    through_sequence: int,
    through_fingerprint: str,
    content: str,
) -> BookOverview:
    return BookOverview(
        uuid4().hex,
        book_id,
        kind,
        through_sequence,
        through_fingerprint,
        content,
        datetime.now(UTC),
    )


def new_position(
    *,
    book_id: str,
    kind: SummaryKind,
    section_path: tuple[str, ...],
    through_sequence: int,
    through_fingerprint: str = "",
) -> ReadingPosition:
    return ReadingPosition(
        uuid4().hex,
        book_id,
        kind,
        section_path,
        through_sequence,
        datetime.now(UTC),
        through_fingerprint,
    )


def _section_from_row(r: sqlite3.Row) -> SectionSummary:
    return SectionSummary(
        id=r["id"],
        book_id=r["book_id"],
        kind=cast(SummaryKind, r["kind"]),
        section_path=tuple(json.loads(r["section_path"])),
        label=r["label"],
        start_sequence=r["start_sequence"],
        end_sequence=r["end_sequence"],
        content_fingerprint=r["content_fingerprint"],
        content=r["content"],
        created_at=datetime.fromisoformat(r["created_at"]),
    )


def _overview_from_row(r: sqlite3.Row) -> BookOverview:
    return BookOverview(
        id=r["id"],
        book_id=r["book_id"],
        kind=cast(SummaryKind, r["kind"]),
        through_sequence=r["through_sequence"],
        through_fingerprint=r["through_fingerprint"],
        content=r["content"],
        created_at=datetime.fromisoformat(r["created_at"]),
    )


def _position_from_row(r: sqlite3.Row) -> ReadingPosition:
    return ReadingPosition(
        id=r["id"],
        book_id=r["book_id"],
        kind=cast(SummaryKind, r["kind"]),
        section_path=tuple(json.loads(r["section_path"])),
        through_sequence=r["through_sequence"],
        created_at=datetime.fromisoformat(r["created_at"]),
        through_fingerprint=r["through_fingerprint"],
    )


class SummaryRepository:
    """Repository for stored summaries, overviews and reading positions."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def add_section_summary(self, s: SectionSummary, *, commit: bool = True) -> None:
        self.conn.execute(
            """
            INSERT INTO section_summaries (id, book_id, kind, section_path, label,
                start_sequence, end_sequence, content_fingerprint, content, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                s.id,
                s.book_id,
                s.kind,
                json.dumps(list(s.section_path)),
                s.label,
                s.start_sequence,
                s.end_sequence,
                s.content_fingerprint,
                s.content,
                s.created_at.isoformat(),
            ),
        )
        if commit:
            self.conn.commit()

    def latest_section_summaries(self, book_id: str, kind: SummaryKind) -> list[SectionSummary]:
        rows = self.conn.execute(
            """
            SELECT * FROM (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY start_sequence, end_sequence
                    ORDER BY created_at DESC, rowid DESC
                ) AS rn
                FROM section_summaries WHERE book_id = ? AND kind = ?
            ) WHERE rn = 1 ORDER BY start_sequence
            """,
            (book_id, kind),
        ).fetchall()
        return [_section_from_row(r) for r in rows]

    def add_overview(self, o: BookOverview, *, commit: bool = True) -> None:
        self.conn.execute(
            """
            INSERT INTO book_overviews (id, book_id, kind, through_sequence,
                through_fingerprint, content, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                o.id,
                o.book_id,
                o.kind,
                o.through_sequence,
                o.through_fingerprint,
                o.content,
                o.created_at.isoformat(),
            ),
        )
        if commit:
            self.conn.commit()

    def overviews(
        self, book_id: str, kind: SummaryKind, through: int | None = None
    ) -> list[BookOverview]:
        """Overviews reaching no further than `through`, newest first."""
        rows = self.conn.execute(
            """
            SELECT * FROM book_overviews
            WHERE book_id = ? AND kind = ? AND (? IS NULL OR through_sequence <= ?)
            ORDER BY created_at DESC, rowid DESC
            """,
            (book_id, kind, through, through),
        ).fetchall()
        return [_overview_from_row(r) for r in rows]

    def latest_overview(
        self, book_id: str, kind: SummaryKind, through: int | None = None
    ) -> BookOverview | None:
        return next(iter(self.overviews(book_id, kind, through)), None)

    def add_position(self, p: ReadingPosition, *, commit: bool = True) -> None:
        self.conn.execute(
            """
            INSERT INTO reading_progress (id, book_id, kind, section_path,
                through_sequence, created_at, through_fingerprint)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                p.id,
                p.book_id,
                p.kind,
                json.dumps(list(p.section_path)),
                p.through_sequence,
                p.created_at.isoformat(),
                p.through_fingerprint,
            ),
        )
        if commit:
            self.conn.commit()

    def latest_position(self, book_id: str, kind: SummaryKind) -> ReadingPosition | None:
        row = self.conn.execute(
            """
            SELECT * FROM reading_progress WHERE book_id = ? AND kind = ?
            ORDER BY created_at DESC, rowid DESC LIMIT 1
            """,
            (book_id, kind),
        ).fetchone()
        return _position_from_row(row) if row else None

    def latest_positions(self) -> list[ReadingPosition]:
        rows = self.conn.execute(
            """
            SELECT * FROM (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY book_id, kind ORDER BY created_at DESC, rowid DESC
                ) AS rn
                FROM reading_progress
            ) WHERE rn = 1 ORDER BY book_id, kind
            """
        ).fetchall()
        return [_position_from_row(r) for r in rows]

    def kinds_with_summaries(self, book_id: str) -> list[SummaryKind]:
        rows = self.conn.execute(
            """
            SELECT kind FROM section_summaries WHERE book_id = ?
            UNION SELECT kind FROM book_overviews WHERE book_id = ?
            ORDER BY kind
            """,
            (book_id, book_id),
        ).fetchall()
        return [cast(SummaryKind, r["kind"]) for r in rows]

    def delete(
        self,
        book_id: str,
        kind: SummaryKind | None,
        *,
        older_versions_only: bool,
        commit: bool = True,
    ) -> int:
        """Delete summaries for a book (all kinds when kind is None).

        With older_versions_only, keeps the latest row per logical key.
        Returns rows deleted across the three tables.
        """
        total = 0
        for table in _TABLES:
            where = "book_id = ?"
            params: tuple[str, ...] = (book_id,)
            if kind is not None:
                where += " AND kind = ?"
                params = (book_id, kind)
            if older_versions_only:
                sql = f"""
                    DELETE FROM {table} WHERE rowid IN (
                        SELECT rowid FROM (
                            SELECT rowid, ROW_NUMBER() OVER (
                                PARTITION BY {_KEYS[table]}
                                ORDER BY created_at DESC, rowid DESC
                            ) AS rn
                            FROM {table} WHERE {where}
                        ) WHERE rn > 1
                    )
                """
            else:
                sql = f"DELETE FROM {table} WHERE {where}"
            total += self.conn.execute(sql, params).rowcount
        if commit:
            self.conn.commit()
        return total

    def repoint(self, old_id: str, new_id: str, *, commit: bool = True) -> None:
        for table in _TABLES:
            self.conn.execute(
                f"UPDATE {table} SET book_id = ? WHERE book_id = ?",
                (new_id, old_id),
            )
        if commit:
            self.conn.commit()

    def count_book_summaries(self, book_id: str) -> int:
        """Saved section summaries and overviews for a book, across kinds (not versions)."""
        row = self.conn.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM (
                    SELECT DISTINCT kind, section_path, start_sequence
                    FROM section_summaries WHERE book_id = ?))
              + (SELECT COUNT(*) FROM (
                    SELECT DISTINCT kind, through_sequence
                    FROM book_overviews WHERE book_id = ?))
            """,
            (book_id, book_id),
        ).fetchone()
        return int(row[0])

    def delete_book(self, book_id: str, *, commit: bool = True) -> None:
        for table in _TABLES:
            self.conn.execute(
                f"DELETE FROM {table} WHERE book_id = ?",
                (book_id,),
            )
        if commit:
            self.conn.commit()
