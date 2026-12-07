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


def build_target_index(connection: sqlite3.Connection) -> dict[str, int]:
    """Map every reference spelling in the vault to the entity it names."""
    index: dict[str, int] = {}
    rows = connection.execute("SELECT id, title, permalink FROM entity").fetchall()
    for row in rows:
        for key in target_keys(row["title"], row["permalink"]):
            # A later entity never overwrites an earlier claim: ambiguous references
            # stay unresolved rather than silently binding to whichever note sorted last.
            index.setdefault(key, row["id"])
    return index


def resolve_pending(
    connection: sqlite3.Connection,
    target_index: dict[str, int] | None = None,
) -> int:
    """Point every resolvable unresolved edge at its target. Returns edges resolved.

    Unresolved rows are the only candidates, so the pass costs the size of the broken
    frontier rather than the size of the graph.
    """
    index = target_index if target_index is not None else build_target_index(connection)
    pending = connection.execute(
        "SELECT id, from_id, to_name FROM relation WHERE to_id IS NULL"
    ).fetchall()

    resolved = 0
    for row in pending:
        for key in target_keys(row["to_name"], None):
            target = index.get(key)
            if target is None or target == row["from_id"]:
                continue
            connection.execute(
                "UPDATE relation SET to_id = ? WHERE id = ?", (target, row["id"])
            )
            resolved += 1
            break
    connection.commit()
    return resolved
