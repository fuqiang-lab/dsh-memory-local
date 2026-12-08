"""Relation target resolution.

An edge is written once, when the source note is indexed, and points at a target that
may not exist yet. Resolution only *enriches* that edge; it never invents or drops one.

Two directions matter:

* a newly seen note can satisfy other notes' unresolved edges (forward references), and
* a note's own edges may point at notes that already exist.

Deleting a target is neither: the foreign key clears ``to_id`` while ``to_name``
survives, which is the same unresolved state as a link to a note not yet written. If
that note is ever created, this pass reconnects the edge. Dropping the edge instead
would report a clean graph over a broken link.
"""

from __future__ import annotations

import sqlite3

from memory.markdown.parser import slugify


def target_keys(title: str, permalink: str | None) -> set[str]:
    """All the spellings under which a note may be referenced."""
    keys: set[str] = set()
    for value in (title, permalink):
        if not value:
            continue
        keys.add(value.casefold())
        slug = slugify(value)
        if slug:
            keys.add(slug)
    return keys


def build_target_index(
    connection: sqlite3.Connection, project_id: int | None = None
) -> dict[str, int]:
    """Map every reference spelling in the vault to the entity it names.

    ``project_id`` limits the index to one project's notes. A key is unique per project,
    which is the point: two projects may each own a note titled "Notes" and the vault-wide
    index would have to leave every reference to either one unresolved. Resolving inside
    the carrying note's project instead lets each note mean its own project's note.
    """
    index: dict[str, int] = {}
    if project_id is None:
        rows = connection.execute(
            "SELECT id, title, permalink, project_id FROM entity"
        ).fetchall()
    else:
        rows = connection.execute(
            "SELECT id, title, permalink, project_id FROM entity WHERE project_id = ?",
            (project_id,),
        ).fetchall()
    for row in rows:
        for key in target_keys(row["title"], row["permalink"]):
            # A later entity never overwrites an earlier claim: ambiguous references
            # stay unresolved rather than silently binding to whichever note sorted last.
            # The key carries the project so one flat dict can serve every project at once
            # while still keeping each project's names separate.
            index.setdefault(_scoped_key(key, row["project_id"]), row["id"])
    return index


def _scoped_key(key: str, project_id: int) -> str:
    return f"{project_id}\x00{key}"


def resolve_pending(
    connection: sqlite3.Connection,
    target_index: dict[str, int] | None = None,
) -> int:
    """Point every resolvable unresolved edge at its target. Returns edges resolved.

    Unresolved rows are the only candidates, so the pass costs the size of the broken
    frontier rather than the size of the graph.

    Every edge resolves inside its own project. A reference the source project cannot
    satisfy stays unresolved even when another project owns a note of that name: the graph
    is what one project's notes say about each other, and an edge into a different project
    would report knowledge the reader cannot reach from where they stand.
    """
    index = target_index if target_index is not None else build_target_index(connection)
    pending = connection.execute(
        "SELECT id, from_id, to_name, project_id FROM relation WHERE to_id IS NULL"
    ).fetchall()

    resolved = 0
    for row in pending:
        for key in target_keys(row["to_name"], None):
            target = index.get(_scoped_key(key, row["project_id"]))
            if target is None or target == row["from_id"]:
                continue
            connection.execute(
                "UPDATE relation SET to_id = ? WHERE id = ?", (target, row["id"])
            )
            resolved += 1
            break
    connection.commit()
    return resolved
