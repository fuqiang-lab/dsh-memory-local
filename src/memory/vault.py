"""The vault boundary: note writes and the filesystem they land in.

Two rules shape this module.

**The file is the authority, so a write is finished when the file is.** The service derives
the note once, lands it atomically, and only then projects it -- reading back the bytes
that are actually on disk rather than the bytes it meant to write. Anything else leaves a
gap where the index and the file can disagree about the same note.

**Concurrency is optimistic and its failures are distinguishable.** A caller that read a
note passes the checksum it read; if the note moved on, the write is refused. Refusing is
always better than clobbering, and a refusal that says "this note no longer exists" must
never be reported as "someone else edited it": the first tells the caller to create, the
second to re-read.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from memory.index.project import delete_entity, project_note
from memory.markdown.parser import split_frontmatter, slugify
from memory.markdown.render import merge_frontmatter, render_document, with_permalink
from memory.markdown.sections import SectionError as _SectionError
from memory.markdown.sections import apply_edit


class NoteError(Exception):
    """Base class for note operation failures."""


class NoteNotFound(NoteError):
    """The note the caller named does not exist."""


class NoteExists(NoteError):
    """A note already occupies the target path."""


class AmbiguousNote(NoteError):
    """An identifier matched more than one note."""


class ChecksumConflict(NoteError):
    """The note changed since the caller read it."""

    def __init__(self, message: str, *, expected: str, actual: str) -> None:
        super().__init__(message)
        self.expected = expected
        self.actual = actual


class NoteContentError(NoteError):
    """The requested change could not be applied to the note's text."""


@dataclass(frozen=True, slots=True)
class NoteWriteResult:
    file_path: str
    entity_id: int
    external_id: str
    permalink: str | None
    checksum: str
    operation: str


def _relative(value: str) -> str:
    return value.replace("\\", "/").strip("/")


def _with_md_suffix(value: str) -> str:
    return value if value.endswith(".md") else f"{value}.md"


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def file_checksum(absolute: Path) -> str | None:
    """The checksum of the file as it is right now, or None when there is no file."""
    if not absolute.exists():
        return None
    return _digest(absolute.read_bytes())


def atomic_write(absolute: Path, payload: bytes) -> None:
    """Land bytes at a path so no reader can observe a half-written note.

    Written to a sibling temp file, flushed to the device, then renamed. The rename is the
    only step that makes the note visible, and on every supported filesystem it is atomic
    within a directory -- which is exactly why the temp file must be a sibling.
    """
    absolute.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        dir=str(absolute.parent), prefix=f".{absolute.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, absolute)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def resolve_note(
    connection: sqlite3.Connection, identifier: str, *, project_id: int | None = None
) -> sqlite3.Row | None:
    """Resolve an identifier by path, permalink, or title.

Ambiguity is an error rather than a coin flip: editing the wrong note because two
share a title is not a failure the caller can notice afterwards.

``project_id`` limits the lookup to one project. Without it the search covers the whole
vault, which is what a corresponding title collision across projects makes ambiguous --
the same two notes that resolve cleanly inside their own projects.
"""
    normalized = _with_md_suffix(_relative(identifier)) if "/" in identifier else identifier
    scope = " AND project_id = ?" if project_id is not None else ""
    scope_params: tuple = (project_id,) if project_id is not None else ()
    for column in ("file_path", "permalink"):
        row = connection.execute(
            f"SELECT * FROM entity WHERE {column} = ?{scope}", (normalized, *scope_params)
        ).fetchone()
        if row is not None:
            return row
        if normalized != identifier:
            row = connection.execute(
                f"SELECT * FROM entity WHERE {column} = ?{scope}",
                (identifier, *scope_params),
            ).fetchone()
            if row is not None:
                return row

    rows = connection.execute(
        f"SELECT * FROM entity WHERE lower(title) = lower(?){scope}",
        (identifier, *scope_params),
    ).fetchall()
    if len(rows) > 1:
        raise AmbiguousNote(
            f"{identifier!r} matches {len(rows)} notes; use a path or permalink instead"
        )
    return rows[0] if rows else None


def _require(connection: sqlite3.Connection, identifier: str) -> sqlite3.Row:
    row = resolve_note(connection, identifier)
    if row is None:
        raise NoteNotFound(f"no note matches {identifier!r}")
    return row


def _target_path(
    identifier: str | None, title: str | None, directory: str | None
) -> str:
    if identifier:
        return _with_md_suffix(_relative(identifier))
    if not title:
        raise NoteContentError("give a path (identifier) or a title and directory")
    folder = _relative(directory) if directory not in (None, "", ".", "/") else ""
    name = _with_md_suffix(slugify(title) or "note")
    return f"{folder}/{name}" if folder else name


def _check_guard(
    absolute: Path, expected_checksum: str | None
) -> str | None:
    """Apply the caller's revision guard. Returns the checksum observed."""
    actual = file_checksum(absolute)
    if expected_checksum is None:
        return actual
    if actual is None:
        raise NoteNotFound(
            "expected_checksum was given but the note no longer exists on disk"
        )
    if actual != expected_checksum:
        raise ChecksumConflict(
            "the note changed since it was read; re-read it and retry",
            expected=expected_checksum,
            actual=actual,
        )
    return actual


def write_note(
    connection: sqlite3.Connection,
    vault_root: Path,
    *,
    content: str,
    identifier: str | None = None,
    title: str | None = None,
    directory: str | None = None,
    note_type: str | None = None,
    tags: list[str] | tuple[str, ...] | None = None,
    metadata: dict[str, Any] | None = None,
    overwrite: bool = False,
    expected_checksum: str | None = None,
) -> NoteWriteResult:
    """Create a note, or replace the whole of an existing one."""
    incoming_frontmatter, incoming_body = split_frontmatter(content)

    existing = resolve_note(connection, identifier) if identifier else None
    if existing is not None:
        relative = existing["file_path"]
    else:
        relative = _target_path(
            identifier, title or incoming_frontmatter.get("title"), directory
        )

    absolute = vault_root / relative
    actual = _check_guard(absolute, expected_checksum)

    # A file on disk that the index does not know about is still a note. Overwriting it
    # silently would destroy content the caller never read.
    if absolute.exists() and existing is None and not overwrite:
        raise NoteExists(f"{relative} already exists; pass overwrite to replace it")
    if existing is not None and not overwrite and expected_checksum is None:
        raise NoteExists(f"{relative} already exists; pass overwrite to replace it")

    previous_frontmatter: dict[str, Any] = {}
    if absolute.exists():
        previous_frontmatter, _ = split_frontmatter(absolute.read_text(encoding="utf-8"))

    overrides: dict[str, Any] = {}
    if note_type is not None:
        overrides["type"] = note_type
    if tags is not None:
        overrides["tags"] = list(tags)
    if metadata:
        overrides.update(metadata)
    # `title` is only the fallback for naming the file; content and arguments win.
    if title is not None and "title" not in incoming_frontmatter:
        overrides["title"] = title

    merged = merge_frontmatter(previous_frontmatter, incoming_frontmatter, overrides)

    if existing is not None and existing["permalink"]:
        permalink = existing["permalink"]
    else:
        permalink = str(merged.get("permalink") or "").strip() or slugify(
            str(merged.get("title") or Path(relative).stem)
        ) or Path(relative).stem
    merged = with_permalink(merged, permalink)

    document = render_document(merged, incoming_body)
    payload = document.encode("utf-8")
    atomic_write(absolute, payload)

    projected = project_note(connection, vault_root, relative, source="agent")
    return NoteWriteResult(
        file_path=relative,
        entity_id=projected.entity_id,
        external_id=projected.external_id,
        permalink=projected.permalink,
        checksum=_digest(payload),
        operation=projected.operation,
    )


def edit_note(
    connection: sqlite3.Connection,
    vault_root: Path,
    identifier: str,
    *,
    section: str,
    content: str,
    mode: str = "replace",
    expected_checksum: str | None = None,
) -> NoteWriteResult:
    """Change one section of a note, leaving the rest untouched."""
    row = _require(connection, identifier)
    relative = row["file_path"]
    absolute = vault_root / relative

    _check_guard(absolute, expected_checksum)

    original = absolute.read_text(encoding="utf-8")
    try:
        edited = apply_edit(original, section, content, mode=mode)
    except _SectionError as error:
        raise NoteContentError(str(error)) from error

    payload = edited.encode("utf-8")
    atomic_write(absolute, payload)

    projected = project_note(connection, vault_root, relative, source="agent")
    return NoteWriteResult(
        file_path=relative,
        entity_id=projected.entity_id,
        external_id=projected.external_id,
        permalink=projected.permalink,
        checksum=_digest(payload),
        operation=projected.operation,
    )


def move_note(
    connection: sqlite3.Connection,
    vault_root: Path,
    identifier: str,
    *,
    to_path: str,
) -> NoteWriteResult:
    """Relocate a note on disk.

    ``external_id`` and ``permalink`` survive: one is the note's identity and the other is
    its address, and neither is its location. Only ``file_path`` changes, which is why a
    move is the one operation that must not re-derive the note's semantics.
    """
    row = _require(connection, identifier)
    old_relative = row["file_path"]
    old_absolute = vault_root / old_relative
    new_relative = _with_md_suffix(_relative(to_path))

    if new_relative == old_relative:
        raise NoteContentError("source and destination are the same path")
    if (vault_root / new_relative).exists():
        raise NoteExists(f"{new_relative} already exists")

    payload = old_absolute.read_bytes()
    atomic_write(vault_root / new_relative, payload)
    old_absolute.unlink()

    # Repoint the row before projecting so the projection updates this note rather than
    # creating a second one at the new path. Clearing the checksum forces the re-read.
    with connection:
        connection.execute(
            "UPDATE entity SET file_path = ?, checksum = NULL WHERE id = ?",
            (new_relative, row["id"]),
        )

    projected = project_note(
        connection,
        vault_root,
        new_relative,
        source="agent",
        operation_override="moved",
        previous_file_path=old_relative,
    )
    return NoteWriteResult(
        file_path=new_relative,
        entity_id=projected.entity_id,
        external_id=projected.external_id,
        permalink=projected.permalink,
        checksum=_digest(payload),
        operation="moved",
    )


def delete_note(
    connection: sqlite3.Connection,
    vault_root: Path,
    identifier: str,
    *,
    keep_file: bool = False,
) -> str:
    """Remove a note. Returns the path that was removed.

    The file goes first: it is the canonical content, so a delete that removed only the
    index would report success over a note that still says what it always said.
    """
    row = _require(connection, identifier)
    relative = row["file_path"]
    absolute = vault_root / relative

    if not keep_file and absolute.exists():
        absolute.unlink()
    delete_entity(connection, relative, source="agent")
    return relative
