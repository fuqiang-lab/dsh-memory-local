"""The agent-facing surface.

These are plain functions, deliberately. An agent adapter (MCP, a CLI, a script) is a thin
translation layer over them, so the behaviour worth testing lives here rather than inside a
protocol binding. It also means the protocol's SDK stays an optional dependency: the tools
are usable, and testable, without it.

Every tool opens and closes its own index connection. An agent should not have to know that
a connection exists, and a long-lived handle to a file that another process may be watching
is a liability rather than an optimisation.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from memory import vault as notes
from memory.index.project import reindex_vault
from memory.retrieval.context import MAX_DEPTH, build_context, project_subgraph
from memory.retrieval.query import (
    QueryError,
    SearchItemType,
    SearchMode,
    SearchQuery,
    parse_since,
    resolve_mode,
)
from memory.retrieval.search import search as run_search
from memory.retrieval.semantic import create_semantic_index
from memory.retrieval.timeline import recent_changes
from memory.store.db import connect, index_path
from memory.sync.reconcile import detect_drift
from memory.temporal import parse_temporal_filter


def _open(vault_root: Path) -> sqlite3.Connection:
    return connect(index_path(Path(vault_root)))


def _item_types(values: list[str] | tuple[str, ...] | None) -> tuple[SearchItemType, ...] | None:
    if not values:
        return None
    return tuple(SearchItemType(value) for value in values)


def window_label(
    connection: sqlite3.Connection, row_type: str, ref_id: int
) -> str | None:
    """Render the authored validity interval of one observation or relation."""
    row = connection.execute(
        "SELECT time_kind, lower_value, upper_value, lower_inclusive, upper_inclusive, "
        "       is_empty FROM memory_time WHERE source_type = ? AND source_id = ?",
        (row_type, ref_id),
    ).fetchone()
    if row is None:
        return None
    if row["is_empty"]:
        return f"{row['time_kind']} empty"
    lower = "" if row["lower_value"] is None else row["lower_value"]
    upper = "" if row["upper_value"] is None else row["upper_value"]
    opening = "[" if row["lower_inclusive"] else "("
    closing = "]" if row["upper_inclusive"] else ")"
    return f"{row['time_kind']} {opening}{lower},{upper}{closing}"


def note_payload(
    connection: sqlite3.Connection, row: sqlite3.Row, body: str
) -> dict[str, Any]:
    """A note as an agent sees it: identity, statements, edges, and raw Markdown."""
    observations = connection.execute(
        "SELECT id, category, content, context, tags FROM observation "
        "WHERE entity_id = ? ORDER BY ord",
        (row["id"],),
    ).fetchall()
    relations = connection.execute(
        """
        SELECT r.id, r.relation_type, r.to_name, r.context, r.to_id,
               e.permalink AS target
          FROM relation r
          LEFT JOIN entity e ON e.id = r.to_id
         WHERE r.from_id = ? ORDER BY r.ord
        """,
        (row["id"],),
    ).fetchall()
    return {
        "file_path": row["file_path"],
        "permalink": row["permalink"],
        "external_id": row["external_id"],
        "title": row["title"],
        "note_type": row["note_type"],
        "checksum": row["checksum"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "metadata": json.loads(row["metadata"]),
        "observations": [
            {
                "category": item["category"],
                "content": item["content"],
                "context": item["context"],
                "tags": json.loads(item["tags"]),
                "valid_time": window_label(connection, "observation", item["id"]),
            }
            for item in observations
        ],
        "relations": [
            {
                "relation_type": item["relation_type"],
                "to_name": item["to_name"],
                "to_permalink": item["target"],
                "resolved": item["to_id"] is not None,
                "context": item["context"],
                "valid_time": window_label(connection, "relation", item["id"]),
            }
            for item in relations
        ],
        "body": body,
    }


# --- tools -----------------------------------------------------------------------


def note_read(vault_root: Path, identifier: str) -> dict[str, Any]:
    vault_root = Path(vault_root)
    connection = _open(vault_root)
    try:
        row = notes.resolve_note(connection, identifier)
        if row is None:
            raise notes.NoteNotFound(f"no note matches {identifier!r}")
        absolute = vault_root / row["file_path"]
        body = absolute.read_text(encoding="utf-8") if absolute.exists() else ""
        return note_payload(connection, row, body)
    finally:
        connection.close()


def note_write(
    vault_root: Path,
    *,
    content: str,
    identifier: str | None = None,
    title: str | None = None,
    directory: str | None = None,
    note_type: str | None = None,
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    overwrite: bool = False,
    expected_checksum: str | None = None,
) -> dict[str, Any]:
    vault_root = Path(vault_root)
    connection = _open(vault_root)
    try:
        result = notes.write_note(
            connection,
            vault_root,
            content=content,
            identifier=identifier,
            title=title,
            directory=directory,
            note_type=note_type,
            tags=tags,
            metadata=metadata,
            overwrite=overwrite,
            expected_checksum=expected_checksum,
        )
        return {
            "file_path": result.file_path,
            "permalink": result.permalink,
            "external_id": result.external_id,
            "checksum": result.checksum,
            "operation": result.operation,
        }
    finally:
        connection.close()


def note_edit(
    vault_root: Path,
    identifier: str,
    *,
    section: str,
    content: str,
    mode: str = "replace",
    expected_checksum: str | None = None,
) -> dict[str, Any]:
    vault_root = Path(vault_root)
    connection = _open(vault_root)
    try:
        result = notes.edit_note(
            connection,
            vault_root,
            identifier,
            section=section,
            content=content,
            mode=mode,
            expected_checksum=expected_checksum,
        )
        return {
            "file_path": result.file_path,
            "permalink": result.permalink,
            "checksum": result.checksum,
            "operation": result.operation,
        }
    finally:
        connection.close()


def note_move(vault_root: Path, identifier: str, *, to_path: str) -> dict[str, Any]:
    vault_root = Path(vault_root)
    connection = _open(vault_root)
    try:
        result = notes.move_note(connection, vault_root, identifier, to_path=to_path)
        return {
            "file_path": result.file_path,
            "permalink": result.permalink,
            "external_id": result.external_id,
            "operation": result.operation,
        }
    finally:
        connection.close()


def note_delete(
    vault_root: Path, identifier: str, *, keep_file: bool = False
) -> dict[str, Any]:
    vault_root = Path(vault_root)
    connection = _open(vault_root)
    try:
        removed = notes.delete_note(
            connection, vault_root, identifier, keep_file=keep_file
        )
        return {"removed": removed, "file_kept": keep_file}
    finally:
        connection.close()


def note_search(
    vault_root: Path,
    *,
    query: str | None = None,
    mode: str = "text",
    items: list[str] | None = None,
    note_types: list[str] | None = None,
    categories: list[str] | None = None,
    since: str | None = None,
    valid_at: str | None = None,
    valid_overlaps: str | None = None,
    time_kind: str | None = None,
    limit: int = 10,
    offset: int = 0,
) -> dict[str, Any]:
    vault_root = Path(vault_root)
    requested = SearchMode(mode)
    temporal = parse_temporal_filter(
        valid_at=valid_at, valid_overlaps=valid_overlaps, time_kind=time_kind
    )
    search_query = SearchQuery(
        text=query,
        item_types=_item_types(items),
        note_types=tuple(note_types or ()),
        categories=tuple(categories or ()),
        since=parse_since(since),
        temporal=temporal,
        mode=requested,
        limit=limit,
        offset=offset,
    )

    connection = _open(vault_root)
    try:
        semantic = (
            create_semantic_index(connection) if requested is not SearchMode.TEXT else None
        )
        effective = resolve_mode(requested, semantic is not None)
        hits = run_search(connection, search_query, semantic=semantic)
        return {
            "mode_requested": requested.value,
            "mode_used": effective.value,
            "degraded": effective is not requested,
            "results": [
                {
                    "row_type": hit.row_type,
                    "title": hit.title,
                    "file_path": hit.file_path,
                    "permalink": hit.permalink,
                    "snippet": hit.snippet,
                    "score": hit.score,
                    "metadata": hit.metadata,
                    "valid_time": window_label(connection, hit.row_type, hit.ref_id),
                }
                for hit in hits
            ],
        }
    finally:
        connection.close()


def note_context(
    vault_root: Path,
    identifier: str,
    *,
    depth: int = 1,
    since: str | None = None,
    max_related: int = 10,
    relation_types: list[str] | None = None,
) -> dict[str, Any]:
    if depth < 0 or depth > MAX_DEPTH:
        raise ValueError(f"depth must be between 0 and {MAX_DEPTH}")
    vault_root = Path(vault_root)
    connection = _open(vault_root)
    try:
        return build_context(
            connection,
            vault_root,
            identifier,
            depth=depth,
            since=parse_since(since),
            max_related=max_related,
            relation_types=relation_types,
        )
    finally:
        connection.close()


def project_graph(
    vault_root: Path,
    project: str,
    *,
    limit: int | None = None,
    offset: int = 0,
    connected_only: bool = False,
    relation_types: list[str] | None = None,
) -> dict[str, Any]:
    """One project's subgraph: its notes and the edges between them."""
    vault_root = Path(vault_root)
    connection = _open(vault_root)
    try:
        return project_subgraph(
            connection,
            project,
            limit=limit,
            offset=offset,
            connected_only=connected_only,
            relation_types=relation_types,
        )
    finally:
        connection.close()


def note_recent(
    vault_root: Path,
    *,
    since: str | None = None,
    limit: int = 20,
    operations: list[str] | None = None,
) -> dict[str, Any]:
    vault_root = Path(vault_root)
    connection = _open(vault_root)
    try:
        return {
            "changes": recent_changes(
                connection,
                since=parse_since(since),
                limit=limit,
                operations=tuple(operations) if operations else None,
            )
        }
    finally:
        connection.close()


def note_doctor(vault_root: Path, *, verify: bool = False) -> dict[str, Any]:
    vault_root = Path(vault_root)
    connection = _open(vault_root)
    try:
        report = detect_drift(connection, vault_root, verify=verify)
        return {
            "clean": report.is_clean,
            "problems": report.problems,
            "missing_on_disk": list(report.missing_on_disk),
            "not_indexed": list(report.not_indexed),
            "checksum_mismatch": list(report.checksum_mismatch),
            "unresolved_relations": report.unresolved_relations,
            "search_rows": report.search_rows,
            "fts_rows": report.fts_rows,
            "intervals": report.intervals,
        }
    finally:
        connection.close()


def note_reindex(vault_root: Path, *, prune: bool = True) -> dict[str, Any]:
    vault_root = Path(vault_root)
    connection = _open(vault_root)
    try:
        result = reindex_vault(connection, vault_root, prune=prune)
        return {
            "scanned": result.scanned,
            "created": result.created,
            "updated": result.updated,
            "unchanged": result.unchanged,
            "pruned": result.pruned,
            "intervals": result.temporal_rows,
            "resolved": result.resolved,
            "warnings": list(result.warnings),
        }
    finally:
        connection.close()


__all__ = [
    "QueryError",
    "note_context",
    "note_delete",
    "note_doctor",
    "note_edit",
    "note_move",
    "note_read",
    "note_recent",
    "note_reindex",
    "note_search",
    "note_write",
]
