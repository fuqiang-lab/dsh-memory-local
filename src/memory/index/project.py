"""Project notes from Markdown into the index.

This is the only module that turns parsed Markdown into rows. The projection is a pure
function of the file on disk: read the bytes, parse *those* bytes, replace the derived
rows for that entity. Nothing is patched incrementally, so a reindex always converges to
the same result as an incremental write would.

Order matters and is deliberate:

1. read the bytes that are actually on disk (not the bytes we intended to write),
2. parse them,
3. replace the entity's derived rows in one transaction,
4. append the change journal,
5. resolve edges pointing at references that now exist.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path

from memory.index.resolve import build_target_index, resolve_pending
from memory.index.search import delete_search_rows, project_search_rows
from memory.index.temporal_index import (
    SOURCE_OBSERVATION,
    SOURCE_RELATION,
    QualifiedSource,
    project_temporal_rows,
)
from memory.markdown.parser import parse_file_timestamps, parse_note, slugify
from memory.store.projects import (
    ProjectLayout,
    load_layout,
    project_for_path,
    top_level_directories,
)
from memory.timefmt import format_instant, now_canonical

DEFAULT_NOTE_TYPE = "note"
SKIP_DIRECTORIES = frozenset({".memory", ".git", ".obsidian", "node_modules"})


@dataclass(frozen=True, slots=True)
class ProjectionResult:
    file_path: str
    entity_id: int
    external_id: str
    permalink: str
    operation: str  # 'created' | 'updated' | 'unchanged'
    observations: int
    relations: int
    temporal_rows: int = 0
    search_rows: int = 0
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReindexResult:
    scanned: int
    created: int
    updated: int
    unchanged: int
    pruned: int
    resolved: int
    temporal_rows: int = 0
    warnings: tuple[str, ...] = ()


def checksum_of(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _unchanged_result(
    connection: sqlite3.Connection,
    existing: sqlite3.Row,
    *,
    warnings: tuple[str, ...] = (),
) -> ProjectionResult:
    """Report an already-current note without touching a single row."""
    counts = connection.execute(
        "SELECT (SELECT COUNT(*) FROM observation WHERE entity_id = ?) AS observations,"
        "       (SELECT COUNT(*) FROM relation WHERE from_id = ?) AS relations",
        (existing["id"], existing["id"]),
    ).fetchone()
    return ProjectionResult(
        file_path=existing["file_path"],
        entity_id=existing["id"],
        external_id=existing["external_id"],
        permalink=existing["permalink"],
        operation="unchanged",
        observations=counts["observations"],
        relations=counts["relations"],
        warnings=warnings,
    )


def _unique_permalink(
    connection: sqlite3.Connection, desired: str, file_path: str, entity_id: int | None
) -> str:
    """Keep a derived permalink unique without silently renaming an existing one.

    Falls back to the note's path so two notes titled `Notes` in different folders both
    keep a stable, distinct address instead of racing for the same slug.
    """
    suffix = 1
    candidate = desired
    stem = file_path[:-3] if file_path.endswith(".md") else file_path
    while True:
        row = connection.execute(
            "SELECT id FROM entity WHERE permalink = ? AND id IS NOT ?",
            (candidate, entity_id),
        ).fetchone()
        if row is None:
            return candidate
        if suffix == 1 and slugify(stem):
            candidate = slugify(stem)
        else:
            suffix += 1
            candidate = f"{slugify(stem) or desired}-{suffix}"


def project_note(
    connection: sqlite3.Connection,
    vault_root: Path,
    file_path: str,
    *,
    source: str = "manual",
    target_index: dict[str, int] | None = None,
    trust_stat: bool = False,
    operation_override: str | None = None,
    previous_file_path: str | None = None,
    recheck_warnings: bool = False,
    layout: ProjectLayout | None = None,
) -> ProjectionResult:
    """Index one note from its file on disk."""
    relative = file_path.replace("\\", "/").lstrip("/")
    absolute = vault_root / relative
    stats = absolute.stat()

    existing = connection.execute(
        "SELECT * FROM entity WHERE file_path = ?", (relative,)
    ).fetchone()

    # Fast path: an unchanged size and mtime is enough to skip reading the file at all.
    # A vault-wide poll then costs one stat per note instead of a full read of every note.
    # Only callers that opt in trust it, because a filesystem with coarse timestamps could
    # otherwise hide two writes within one tick.
    if (
        trust_stat
        and existing is not None
        and existing["mtime"] == stats.st_mtime
        and existing["size"] == stats.st_size
    ):
        return _unchanged_result(connection, existing)

    payload = absolute.read_bytes()
    text = payload.decode("utf-8")
    digest = checksum_of(payload)

    if existing is not None and existing["checksum"] == digest:
        # The rows are already current, so nothing is rewritten. A caller that reports
        # warnings still gets them: a line the author cannot see reported again after the
        # first run reads as a line that is fine. Re-parsing is the only way to know, and
        # it costs one parse per note on a run that already read every byte.
        unchanged_warnings: tuple[str, ...] = ()
        if recheck_warnings:
            created_fallback, _ = parse_file_timestamps(stats.st_mtime, stats.st_ctime)
            unchanged_warnings = parse_note(
                text,
                file_path=relative,
                fallback_created_at=existing["created_at"] or created_fallback,
                fallback_updated_at=existing["updated_at"],
                default_type=DEFAULT_NOTE_TYPE,
            ).warnings
        return _unchanged_result(connection, existing, warnings=unchanged_warnings)

    # A note with no canonical `created` keeps the value it was first indexed with, so
    # reindexing or copying a file cannot rewrite when the note came into being.
    file_created, file_updated = parse_file_timestamps(stats.st_mtime, stats.st_ctime)
    fallback_created = existing["created_at"] if existing is not None else file_created
    parsed = parse_note(
        text,
        file_path=relative,
        fallback_created_at=fallback_created,
        fallback_updated_at=file_updated,
        default_type=DEFAULT_NOTE_TYPE,
    )

    entity_id = existing["id"] if existing is not None else None
    if parsed.permalink_explicit:
        permalink = _unique_permalink(connection, parsed.permalink, relative, entity_id)
    elif existing is not None and existing["permalink"]:
        # Derived addresses are assigned once and never silently recomputed: a retitled
        # note keeps its address, because everything pointing at it still uses that one.
        permalink = existing["permalink"]
    else:
        permalink = _unique_permalink(connection, parsed.permalink, relative, entity_id)

    operation = operation_override or ("updated" if existing is not None else "created")

    # The note's project is decided by its path, not by its content, so it needs no parse.
    # Resolving it here (rather than at the entrypoint) keeps every caller honest: a note
    # cannot be projected into no project, because the row cannot be written without one.
    layout = layout or load_layout(vault_root, directories=top_level_directories(connection))
    project_id = project_for_path(
        connection, relative, layout, created_at=now_canonical()
    )

    with connection:
        if existing is not None:
            connection.execute(
                """
                UPDATE entity
                   SET project_id = ?, permalink = ?, title = ?, note_type = ?, metadata = ?,
                       checksum = ?, mtime = ?, size = ?, created_at = ?, updated_at = ?
                 WHERE id = ?
                """,
                (
                    project_id,
                    permalink,
                    parsed.title,
                    parsed.note_type,
                    json.dumps(parsed.metadata, ensure_ascii=False, sort_keys=True),
                    digest,
                    stats.st_mtime,
                    stats.st_size,
                    parsed.created_at,
                    parsed.updated_at,
                    existing["id"],
                ),
            )
            entity_id = existing["id"]
        else:
            cursor = connection.execute(
                """
                INSERT INTO entity
                    (project_id, external_id, file_path, permalink, title, note_type,
                     metadata, checksum, mtime, size, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    project_id,
                    uuid.uuid4().hex,
                    relative,
                    permalink,
                    parsed.title,
                    parsed.note_type,
                    json.dumps(parsed.metadata, ensure_ascii=False, sort_keys=True),
                    digest,
                    stats.st_mtime,
                    stats.st_size,
                    parsed.created_at,
                    parsed.updated_at,
                ),
            )
            entity_id = int(cursor.lastrowid)

        # Replace rather than patch: the note is the authority for its own rows, so
        # stale observations from a previous revision must not survive an edit.
        connection.execute("DELETE FROM observation WHERE entity_id = ?", (entity_id,))
        connection.execute("DELETE FROM relation WHERE from_id = ?", (entity_id,))

        # Insert row by row rather than executemany: the temporal projection needs the
        # generated ids to address each observation and relation it qualifies.
        temporal_sources: list[QualifiedSource] = []
        for ordinal, observation in enumerate(parsed.observations):
            cursor = connection.execute(
                """
                INSERT INTO observation
                    (project_id, entity_id, ord, category, content, context, tags)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    project_id,
                    entity_id,
                    ordinal,
                    observation.category,
                    observation.content,
                    observation.context,
                    json.dumps(list(observation.tags), ensure_ascii=False),
                ),
            )
            temporal_sources.append(
                QualifiedSource(
                    source_type=SOURCE_OBSERVATION,
                    source_id=int(cursor.lastrowid),
                    qualifier=observation.time_qualifier,
                )
            )

        for ordinal, relation in enumerate(parsed.relations):
            cursor = connection.execute(
                """
                INSERT INTO relation
                    (project_id, from_id, to_id, to_name, relation_type, context, ord)
                VALUES (?, ?, NULL, ?, ?, ?, ?)
                """,
                (
                    project_id,
                    entity_id,
                    relation.to_name,
                    relation.relation_type,
                    relation.context,
                    ordinal,
                ),
            )
            temporal_sources.append(
                QualifiedSource(
                    source_type=SOURCE_RELATION,
                    source_id=int(cursor.lastrowid),
                    qualifier=relation.time_qualifier,
                )
            )

        # Derived projections. They are rebuilt from the rows just written, so they can
        # never disagree with the graph about what this note says.
        temporal_rows, projection_warnings = project_temporal_rows(
            connection, entity_id, temporal_sources
        )
        # Parse-time reasons come first: they describe lines the author can fix, whereas a
        # projection warning describes a qualifier that already parsed.
        warnings = [*parsed.warnings, *projection_warnings]
        search_rows = project_search_rows(connection, entity_id, parsed.body)
        connection.execute(
            """
            INSERT INTO change_log
                (project_id, entity_id, operation, file_path, prev_file_path, checksum,
                 source, at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                project_id,
                entity_id,
                operation,
                relative,
                previous_file_path,
                digest,
                source,
                now_canonical(),
            ),
        )

    # A full reindex resolves the graph once at the end; a single write resolves it now,
    # because this note may have just satisfied another note's forward reference.
    if target_index is None:
        resolve_pending(connection)

    return ProjectionResult(
        file_path=relative,
        entity_id=entity_id,
        external_id=connection.execute(
            "SELECT external_id FROM entity WHERE id = ?", (entity_id,)
        ).fetchone()["external_id"],
        permalink=permalink,
        operation=operation,
        observations=len(parsed.observations),
        relations=len(parsed.relations),
        temporal_rows=temporal_rows,
        search_rows=search_rows,
        warnings=tuple(warnings),
    )


def delete_entity(
    connection: sqlite3.Connection, file_path: str, *, source: str = "manual"
) -> bool:
    """Remove a note's index rows.

    Observations and the note's own outgoing edges go with it. Inbound edges stay,
    left unresolved by the foreign key, because the source note still says `[[this]]`.
    """
    relative = file_path.replace("\\", "/").lstrip("/")
    row = connection.execute(
        "SELECT id, project_id FROM entity WHERE file_path = ?", (relative,)
    ).fetchone()
    if row is None:
        return False
    with connection:
        connection.execute(
            """
            INSERT INTO change_log
                (project_id, entity_id, operation, file_path, prev_file_path, checksum,
                 source, at)
            VALUES (?, ?, 'deleted', ?, NULL, NULL, ?, ?)
            """,
            (row["project_id"], row["id"], relative, source, now_canonical()),
        )
        # The foreign key cascades search_row and memory_time away, but a full-text table
        # cannot be part of a foreign key, so its entries have to be removed by hand.
        delete_search_rows(connection, row["id"])
        connection.execute("DELETE FROM entity WHERE id = ?", (row["id"],))
    return True


def iter_markdown_files(vault_root: Path) -> list[str]:
    """Every indexable Markdown file, as vault-relative POSIX paths."""
    found: list[str] = []
    for path in sorted(vault_root.rglob("*.md")):
        if any(part in SKIP_DIRECTORIES for part in path.parts):
            continue
        if not path.is_file():
            continue
        found.append(path.relative_to(vault_root).as_posix())
    return found


def reindex_vault(
    connection: sqlite3.Connection,
    vault_root: Path,
    *,
    prune: bool = True,
    source: str = "reindex",
) -> ReindexResult:
    """Rebuild the index for a whole vault, then resolve the graph once."""
    files = iter_markdown_files(vault_root)
    # One layout for the whole run: the config is read once, and every note in the pass is
    # classified by the same rule. Re-reading per note would let a mid-run config edit put
    # two notes of one project into different projects.
    layout = load_layout(
        vault_root,
        directories=sorted(
            {
                path.split("/", 1)[0]
                for path in files
                if "/" in path
            }
        ),
    )
    index = build_target_index(connection)

    created = updated = unchanged = 0
    temporal_rows = 0
    warnings: list[str] = []
    for file_path in files:
        result = project_note(
            connection,
            vault_root,
            file_path,
            source=source,
            target_index=index,
            recheck_warnings=True,
            layout=layout,
        )
        temporal_rows += result.temporal_rows
        for warning in result.warnings:
            warnings.append(f"{result.file_path}: {warning}")
        if result.operation == "created":
            created += 1
            for key in {result.permalink.casefold(), slugify(result.permalink)}:
                if key:
                    index.setdefault(key, result.entity_id)
        elif result.operation == "updated":
            updated += 1
        else:
            unchanged += 1

    pruned = 0
    if prune:
        present = set(files)
        for row in connection.execute("SELECT id, file_path FROM entity").fetchall():
            if row["file_path"] not in present:
                if delete_entity(connection, row["file_path"], source=source):
                    pruned += 1

    resolved = resolve_pending(connection)

    return ReindexResult(
        scanned=len(files),
        created=created,
        updated=updated,
        unchanged=unchanged,
        pruned=pruned,
        resolved=resolved,
        temporal_rows=temporal_rows,
        warnings=tuple(warnings),
    )
