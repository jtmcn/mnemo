"""Persistence for figures: images in a book and their saved transcriptions."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from pydantic import BaseModel

from mnemo.models import Confidence, FigureKind

_COLUMNS = (
    "id, book_id, href, image_hash, width, height, media_type, label, section_path, "
    "sequences, kind, transcription, rendered, confidence, transcribed_by, "
    "prompt_version, transcribed_at, stale, caption, context"
)


class Figure(BaseModel):
    id: str
    book_id: str
    href: str
    image_hash: str
    width: int
    height: int
    media_type: str
    label: str
    section_path: list[str]
    sequences: list[int]
    kind: FigureKind = "unknown"
    transcription: dict[str, Any] | None = None
    rendered: str | None = None
    confidence: Confidence | None = None
    transcribed_by: str | None = None
    prompt_version: str | None = None
    transcribed_at: str | None = None
    stale: bool = False
    caption: str = ""
    context: str = ""


def _from_row(row: sqlite3.Row | tuple[Any, ...]) -> Figure:
    (fid, book_id, href, image_hash, width, height, media_type, label, section_path) = row[:9]
    (sequences, kind, transcription, rendered, confidence) = row[9:14]
    (by, prompt_version, at, stale, caption, context) = row[14:20]
    return Figure(
        id=fid,
        book_id=book_id,
        href=href,
        image_hash=image_hash,
        width=width,
        height=height,
        media_type=media_type,
        label=label,
        section_path=json.loads(section_path),
        sequences=json.loads(sequences),
        kind=kind,
        transcription=json.loads(transcription) if transcription is not None else None,
        rendered=rendered,
        confidence=confidence,
        transcribed_by=by,
        prompt_version=prompt_version,
        transcribed_at=at,
        stale=bool(stale),
        caption=caption,
        context=context,
    )


class FigureRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def add_many(self, figures: list[Figure], *, commit: bool = True) -> None:
        self.conn.executemany(
            f"INSERT INTO figures ({_COLUMNS}) VALUES ({', '.join('?' * 20)})",
            [
                (
                    f.id,
                    f.book_id,
                    f.href,
                    f.image_hash,
                    f.width,
                    f.height,
                    f.media_type,
                    f.label,
                    json.dumps(f.section_path),
                    json.dumps(f.sequences),
                    f.kind,
                    json.dumps(f.transcription) if f.transcription is not None else None,
                    f.rendered,
                    f.confidence,
                    f.transcribed_by,
                    f.prompt_version,
                    f.transcribed_at,
                    int(f.stale),
                    f.caption,
                    f.context,
                )
                for f in figures
            ],
        )
        if commit:
            self.conn.commit()

    def list_by_book(self, book_id: str) -> list[Figure]:
        rows = self.conn.execute(
            f"SELECT {_COLUMNS} FROM figures WHERE book_id = ?", (book_id,)
        ).fetchall()
        # Sequences are JSON text, so order in Python.
        return sorted((_from_row(r) for r in rows), key=lambda f: f.sequences[:1])

    def get(self, figure_id: str) -> Figure | None:
        row = self.conn.execute(
            f"SELECT {_COLUMNS} FROM figures WHERE id = ?", (figure_id,)
        ).fetchone()
        return _from_row(row) if row else None

    def find_by_label(self, book_id: str, label: str) -> list[Figure]:
        rows = self.conn.execute(
            f"SELECT {_COLUMNS} FROM figures WHERE book_id = ? AND label = ?",
            (book_id, label),
        ).fetchall()
        return sorted((_from_row(r) for r in rows), key=lambda f: f.sequences[:1])

    def save_transcription(
        self,
        figure_id: str,
        *,
        kind: FigureKind,
        transcription: dict[str, Any] | None,
        rendered: str,
        confidence: Confidence,
        transcribed_by: str,
        prompt_version: str,
        transcribed_at: str,
        commit: bool = True,
    ) -> None:
        self.conn.execute(
            "UPDATE figures SET kind = ?, transcription = ?, rendered = ?, confidence = ?, "
            "transcribed_by = ?, prompt_version = ?, transcribed_at = ?, stale = 0 "
            "WHERE id = ?",
            (
                kind,
                json.dumps(transcription) if transcription is not None else None,
                rendered,
                confidence,
                transcribed_by,
                prompt_version,
                transcribed_at,
                figure_id,
            ),
        )
        if commit:
            self.conn.commit()
