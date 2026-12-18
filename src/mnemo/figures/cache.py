"""On-disk cache of figure images: `<db dir>/figures/<book_id>/<sha256>.<ext>`.

The book's own file can move or be evicted from iCloud, so figures are served from here.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from mnemo.storage.database import get_db_path

_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif"}


def image_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def figures_dir(db_path: Path | None) -> Path:
    return (db_path or get_db_path()).parent / "figures"


def image_path(book_id: str, image_hash: str, media_type: str, db_path: Path | None) -> Path:
    ext = _EXTENSIONS.get(media_type, "bin")
    return figures_dir(db_path) / book_id / f"{image_hash}.{ext}"


def _intact(path: Path, digest: str, size: int) -> bool:
    # Size first, so the usual intact file costs one stat plus one read.
    if not path.is_file() or path.stat().st_size != size:
        return False
    return image_hash(path.read_bytes()) == digest


def write_image(book_id: str, data: bytes, media_type: str, db_path: Path | None) -> str:
    """Cache `data` unless an intact copy is already there; returns its sha256."""
    digest = image_hash(data)
    path = image_path(book_id, digest, media_type, db_path)
    if not _intact(path, digest, len(data)):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
    return digest


def remove_images(book_id: str, keep: set[str] | None, db_path: Path | None) -> None:
    """Delete a book's cached images whose hash is not in `keep`; None deletes them all."""
    book_dir = figures_dir(db_path) / book_id
    if not book_dir.is_dir():
        return
    if keep is None:
        shutil.rmtree(book_dir)
        return
    for path in book_dir.iterdir():
        if path.name.split(".", 1)[0] not in keep:
            path.unlink()
