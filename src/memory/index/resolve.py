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


def is_path_target(name: str) -> bool:
    """Whether a relation target addresses a file rather than a title or permalink.

    A path target carries a directory separator, an explicit relative marker, a leading
    slash, or an extension the author wrote. Anything else is a name, and stays with the
    title/permalink index -- adding `.md` to everything would turn a title like
    `getting-started` into a file path it never was.
    """
    cleaned = name.strip()
    if not cleaned:
        return False
    return (
        "/" in cleaned
        or cleaned.startswith("./")
        or cleaned.startswith("../")
        or cleaned.startswith("/")
        or cleaned.casefold().endswith(".md")
    )


def resolve_path_target(source_path: str, target: str) -> str | None:
    """The project-relative path a path target names, from the note that carries it.

    Resolution is against the note's own location, so a note parsed elsewhere or moved
    later still resolves the same way. A leading `/` addresses the project root. A path
    that climbs above the root names nothing, so it is not an edge into this vault.
    """
    cleaned = target.strip().replace("\\", "/")
    if not cleaned:
        return None
    if cleaned.startswith("/"):
        parts: list[str] = []
        remainder = cleaned.lstrip("/")
    else:
        parts = source_path.split("/")[:-1] if "/" in source_path else []
        remainder = cleaned

    for segment in remainder.split("/"):
        if segment in {"", "."}:
            continue
        if segment == "..":
            if not parts:
                # The link escapes the project, and the vault has nothing to resolve to.
                return None
            parts.pop()
            continue
        parts.append(segment)

    return "/".join(parts) if parts else None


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
            "SELECT id, title, permalink, file_path, project_id FROM entity"
        ).fetchall()
    else:
        rows = connection.execute(
            "SELECT id, title, permalink, file_path, project_id "
            "FROM entity WHERE project_id = ?",
            (project_id,),
        ).fetchall()
    for row in rows:
        scoped_project = row["project_id"]
        # A file path is a second, separate namespace: `[[notes/a]]`-style path edges must
        # not bind to a note whose *title* happens to look like that path.
        path_key = _scoped_key(_path_key(row["file_path"]), scoped_project)
        index.setdefault(path_key, row["id"])
        for key in target_keys(row["title"], row["permalink"]):
            # A later entity never overwrites an earlier claim: ambiguous references
            # stay unresolved rather than silently binding to whichever note sorted last.
            # The key carries the project so one flat dict can serve every project at once
            # while still keeping each project's names separate.
            index.setdefault(_scoped_key(key, scoped_project), row["id"])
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

    # Path targets resolve against the carrying note's own directory, so each one names at
    # most one file per source note. Read the source path once per note rather than once
    # per edge.
    source_paths = {
        int(row["id"]): row["file_path"]
        for row in connection.execute("SELECT id, file_path FROM entity").fetchall()
    }

    resolved = 0
    for row in pending:
        source_path = source_paths.get(int(row["from_id"]))
        if source_path is None:  # pragma: no cover - the FK makes this unreachable
            continue
        target = _resolve_target(row, index, source_path)
        if target is None or target == row["from_id"]:
            continue
        connection.execute(
            "UPDATE relation SET to_id = ? WHERE id = ?", (target, row["id"])
        )
        resolved += 1
    connection.commit()
    return resolved


def _resolve_target(row: sqlite3.Row, index: dict[str, int], source_path: str) -> int | None:
    """The entity id one unresolved edge names, or None while it stays unresolved."""
    if is_path_target(row["to_name"]):
        target_path = resolve_path_target(source_path, row["to_name"])
        if target_path is None:
            return None
        # A path names a file, so only an exact file path matches -- never a title, never a
        # slug, never another project. That is the whole point of writing one.
        return index.get(_scoped_key(_path_key(target_path), row["project_id"]))

    for key in target_keys(row["to_name"], None):
        found = index.get(_scoped_key(key, row["project_id"]))
        if found is not None:
            return found
    return None


def _path_key(path: str) -> str:
    """The index key for a file path, marked so it cannot collide with a title."""
    return f"\x00path\x00{path.casefold()}"
