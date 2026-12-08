"""Follow the graph from one note.

Context is what makes memory more than search: a question is usually answered not by the
note that matches best but by what that note connects to.

Two directions matter and both are followed. Outgoing relations say what this note points
at; incoming relations say what points at it, which is how a decision note surfaces the
work that depends on it.

**A hop is one hop.** A design that stores an edge as (relation row -> target row) has to
charge two levels per hop, so a `depth` of 3 silently means 1.5 hops. Here a relation row
already holds both endpoints, so depth counts what a reader expects it to count. This is
the one place where the simpler schema changes observable behaviour, and it changes it for
the better.

**A filtered edge is invisible, not merely hidden.** Two kinds of edge share one table: the
type the author wrote, and the `links_to` the parser infers from any `[[X]]` in prose.
Callers that want only claimed semantics pass `relation_types`, and the excluded edges are
dropped before the walk sees them -- so they consume no hop and lead nowhere. Filtering
after the walk instead would let a discarded edge stop traversal dead and report a smaller
graph than the one asked for.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

from memory.vault import resolve_note

MAX_DEPTH = 5


@dataclass(frozen=True, slots=True)
class RelatedNote:
    entity_id: int
    file_path: str
    title: str
    permalink: str | None
    relation_type: str
    direction: str  # 'out' follows a relation; 'in' finds a backlink
    depth: int
    updated_at: str


@dataclass(frozen=True, slots=True)
class DanglingReference:
    """A link whose target does not exist yet."""

    from_entity_id: int
    relation_type: str
    to_name: str


@dataclass(frozen=True, slots=True)
class SubgraphNode:
    """One note in a project's subgraph."""

    entity_id: int
    external_id: str
    file_path: str
    title: str
    permalink: str | None
    note_type: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class SubgraphEdge:
    """One resolved relation, pointing from one note of the project at another."""

    relation_id: int
    from_entity_id: int
    from_path: str
    to_entity_id: int
    to_path: str
    relation_type: str
    context: str | None


@dataclass(frozen=True, slots=True)
class SubgraphDangling:
    """A relation in the project whose target is not in it."""

    relation_id: int
    from_entity_id: int
    from_path: str
    relation_type: str
    to_name: str


def _observations(connection: sqlite3.Connection, entity_id: int) -> list[dict]:
    rows = connection.execute(
        "SELECT category, content, context, tags FROM observation "
        "WHERE entity_id = ? ORDER BY ord",
        (entity_id,),
    ).fetchall()
    return [
        {
            "category": row["category"],
            "content": row["content"],
            "context": row["context"],
            "tags": json.loads(row["tags"]),
        }
        for row in rows
    ]


def _outgoing(
    connection: sqlite3.Connection, entity_id: int, *, project_id: int | None = None
) -> list[sqlite3.Row]:
    scoped = " AND r.project_id = ?" if project_id is not None else ""
    params: tuple = (entity_id, project_id) if project_id is not None else (entity_id,)
    return connection.execute(
        f"""
        SELECT r.relation_type AS relation_type,
               r.to_id AS other_id,
               r.to_name AS to_name,
               e.file_path AS file_path,
               e.title AS title,
               e.permalink AS permalink,
               e.updated_at AS updated_at
          FROM relation r
          LEFT JOIN entity e ON e.id = r.to_id
         WHERE r.from_id = ?{scoped}
         ORDER BY r.ord
        """,
        params,
    ).fetchall()


def _incoming(
    connection: sqlite3.Connection, entity_id: int, *, project_id: int | None = None
) -> list[sqlite3.Row]:
    scoped = " AND r.project_id = ?" if project_id is not None else ""
    params: tuple = (entity_id, project_id) if project_id is not None else (entity_id,)
    return connection.execute(
        f"""
        SELECT r.relation_type AS relation_type,
               r.from_id AS other_id,
               NULL AS to_name,
               e.file_path AS file_path,
               e.title AS title,
               e.permalink AS permalink,
               e.updated_at AS updated_at
          FROM relation r
          JOIN entity e ON e.id = r.from_id
         WHERE r.to_id = ?{scoped}
         ORDER BY e.updated_at DESC
        """,
        params,
    ).fetchall()


def _wanted_type(
    relation_type: Any, wanted: frozenset[str] | None
) -> bool:
    """True when an edge survives the caller's relation-type filter.

    Compared case-insensitively because a relation type is author-typed text, not an enum:
    ``Depends_On`` and ``depends_on`` are one intention and should not silently diverge.
    """
    if wanted is None:
        return True
    return str(relation_type).casefold() in wanted


def _normalized_types(relation_types: Iterable[str] | None) -> frozenset[str] | None:
    """Fold the caller's filter once. An empty filter means no filter, not no edges."""
    if relation_types is None:
        return None
    cleaned = {str(value).strip().casefold() for value in relation_types}
    cleaned.discard("")
    return frozenset(cleaned) if cleaned else None


def build_context(
    connection: sqlite3.Connection,
    vault_root: Path,
    identifier: str,
    *,
    depth: int = 1,
    since: str | None = None,
    max_related: int = 10,
    include_observations: bool = True,
    relation_types: Iterable[str] | None = None,
) -> dict:
    """Gather a note, the statements it owns, and the notes it connects to."""
    if depth < 0 or depth > MAX_DEPTH:
        raise ValueError(f"depth must be between 0 and {MAX_DEPTH}")

    wanted = _normalized_types(relation_types)

    row = resolve_note(connection, identifier)
    if row is None:
        raise LookupError(f"no note matches {identifier!r}")

    root = {
        "file_path": row["file_path"],
        "permalink": row["permalink"],
        "title": row["title"],
        "note_type": row["note_type"],
        "checksum": row["checksum"],
        "updated_at": row["updated_at"],
    }

    related: list[RelatedNote] = []
    dangling: list[DanglingReference] = []
    seen_dangling: set[tuple[int, str, str]] = set()

    visited = {int(row["id"])}
    frontier: list[tuple[int, int]] = [(int(row["id"]), 0)]
    # The walk stays inside the root note's project. An edge can only ever point at a note
    # in the same project, so this guard is normally a no-op -- it earns its place when a
    # row was written by an older build, moved by hand, or when the project dimension is
    # new and a stale edge survived a migration. Following one would report a note the
    # caller's scope cannot read.
    project_id = int(row["project_id"])

    while frontier and len(related) < max_related:
        next_frontier: list[tuple[int, int]] = []
        for entity_id, level in frontier:
            if level >= depth:
                continue
            for neighbour in _outgoing(connection, entity_id, project_id=project_id):
                if not _wanted_type(neighbour["relation_type"], wanted):
                    continue
                if neighbour["other_id"] is None:
                    key = (entity_id, neighbour["relation_type"], neighbour["to_name"])
                    if key not in seen_dangling:
                        seen_dangling.add(key)
                        dangling.append(
                            DanglingReference(
                                from_entity_id=entity_id,
                                relation_type=neighbour["relation_type"],
                                to_name=neighbour["to_name"],
                            )
                        )
                    continue
                candidate, direction = int(neighbour["other_id"]), "out"
                if candidate in visited:
                    continue
                visited.add(candidate)
                related.append(
                    RelatedNote(
                        entity_id=candidate,
                        file_path=neighbour["file_path"],
                        title=neighbour["title"],
                        permalink=neighbour["permalink"],
                        relation_type=neighbour["relation_type"],
                        direction=direction,
                        depth=level + 1,
                        updated_at=neighbour["updated_at"],
                    )
                )
                next_frontier.append((candidate, level + 1))

            for neighbour in _incoming(connection, entity_id, project_id=project_id):
                if not _wanted_type(neighbour["relation_type"], wanted):
                    continue
                candidate, direction = int(neighbour["other_id"]), "in"
                if candidate in visited:
                    continue
                visited.add(candidate)
                related.append(
                    RelatedNote(
                        entity_id=candidate,
                        file_path=neighbour["file_path"],
                        title=neighbour["title"],
                        permalink=neighbour["permalink"],
                        relation_type=neighbour["relation_type"],
                        direction=direction,
                        depth=level + 1,
                        updated_at=neighbour["updated_at"],
                    )
                )
                next_frontier.append((candidate, level + 1))
        frontier = next_frontier

    if since is not None:
        related = [item for item in related if item.updated_at >= since]

    return {
        "note": root,
        "observations": _observations(connection, int(row["id"]))
        if include_observations
        else [],
        "related": [asdict(item) for item in related[:max_related]],
        "dangling": [asdict(item) for item in dangling],
        # Reported so an empty graph can be read correctly: no edges of these types exist,
        # as opposed to no edges at all.
        "relation_types": sorted(wanted) if wanted is not None else None,
    }


def project_subgraph(
    connection: sqlite3.Connection,
    project: str,
    *,
    limit: int | None = None,
    offset: int = 0,
    connected_only: bool = False,
    relation_types: Iterable[str] | None = None,
) -> dict:
    """One project's notes and the edges between them -- the whole graph, not a walk.

    ``build_context`` answers "what is near this note" from one starting point. This answers
    "what does this project look like": every note it holds and every relation those notes
    declare, with no seed to start from.

    The project may be named by its name or by the directory it owns, because a project is
    named after a directory and a caller will reach for whichever they know. A project that
    has never been indexed is not an error -- it is a project with no notes, which is what
    the caller sees in an empty ``nodes`` list rather than a failure they have to interpret.

    ``total_nodes`` and ``total_edges`` describe the project, not the page, so a caller can
    tell a truncated result from a small project. Edges into another project appear under
    ``dangling``: the relation row exists in this project, but nothing here can satisfy it,
    which is the same state as a link to a note not yet written.
    """
    wanted = _normalized_types(relation_types)
    row = connection.execute(
        "SELECT id, name, root_path FROM project WHERE name = ? OR root_path = ?",
        (project, project.strip("/")),
    ).fetchone()

    project_payload: dict = {
        "id": int(row["id"]) if row is not None else None,
        "name": str(row["name"]) if row is not None else project,
        "root_path": str(row["root_path"]) if row is not None else project.strip("/"),
    }
    if row is None:
        return {
            "project": project_payload,
            "nodes": [],
            "edges": [],
            "dangling": [],
            "relation_types": sorted(wanted) if wanted is not None else None,
            "total_nodes": 0,
            "total_edges": 0,
            "limit": limit,
            "offset": offset,
        }

    project_id = int(row["id"])

    nodes = [
        SubgraphNode(
            entity_id=int(item["id"]),
            external_id=item["external_id"],
            file_path=item["file_path"],
            title=item["title"],
            permalink=item["permalink"],
            note_type=item["note_type"],
            updated_at=item["updated_at"],
        )
        for item in connection.execute(
            """
            SELECT id, external_id, file_path, title, permalink, note_type, updated_at
              FROM entity
             WHERE project_id = ?
             ORDER BY file_path
            """,
            (project_id,),
        )
    ]

    edges: list[SubgraphEdge] = []
    dangling: list[SubgraphDangling] = []
    for item in connection.execute(
        """
        SELECT r.id            AS relation_id,
               r.from_id       AS from_id,
               r.to_id         AS to_id,
               r.relation_type AS relation_type,
               r.context       AS context,
               r.to_name       AS to_name,
               src.file_path   AS from_path,
               dst.file_path   AS to_path
          FROM relation r
          JOIN entity src ON src.id = r.from_id
          LEFT JOIN entity dst ON dst.id = r.to_id
         WHERE r.project_id = ?
         ORDER BY src.file_path, r.ord
        """,
        (project_id,),
    ):
        if not _wanted_type(item["relation_type"], wanted):
            continue
        if item["to_id"] is None:
            dangling.append(
                SubgraphDangling(
                    relation_id=int(item["relation_id"]),
                    from_entity_id=int(item["from_id"]),
                    from_path=item["from_path"],
                    relation_type=item["relation_type"],
                    to_name=item["to_name"],
                )
            )
            continue
        edges.append(
            SubgraphEdge(
                relation_id=int(item["relation_id"]),
                from_entity_id=int(item["from_id"]),
                from_path=item["from_path"],
                to_entity_id=int(item["to_id"]),
                to_path=item["to_path"],
                relation_type=item["relation_type"],
                context=item["context"],
            )
        )

    total_nodes = len(nodes)
    total_edges = len(edges)

    if connected_only:
        # A note participates in the graph when some edge touches it. Isolated notes are
        # excluded before paging so a page of "connected notes" is not filled with nodes
        # that have nothing to show.
        touched = {edge.from_entity_id for edge in edges} | {
            edge.to_entity_id for edge in edges
        }
        nodes = [node for node in nodes if node.entity_id in touched]
        edges = [
            edge
            for edge in edges
            if edge.from_entity_id in touched and edge.to_entity_id in touched
        ]

    window = nodes[offset:] if limit is None else nodes[offset : offset + limit]

    return {
        "project": project_payload,
        "nodes": [asdict(node) for node in window],
        "edges": [asdict(edge) for edge in edges],
        "dangling": [asdict(item) for item in dangling],
        "relation_types": sorted(wanted) if wanted is not None else None,
        "total_nodes": total_nodes,
        "total_edges": total_edges,
        "limit": limit,
        "offset": offset,
    }
