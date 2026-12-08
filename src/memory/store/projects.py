"""Which project a note belongs to, and which notes it can see.

A vault holds several projects. The default rule needs no configuration: the first path
segment of a note is its project, so ``notes/cache.md`` and ``work/api/spec.md`` land in
``notes`` and ``work``. That is enough for a vault that was organised by hand, and it
matches basic-memory's isolation rule -- an entity, the observations and relations it owns,
and the edges those resolve to all live in one project.

What the default rule cannot express is a vault whose top-level directories belong together.
The plugin's own ``sessions/`` and ``captures/`` are written by tooling, not chosen as
knowledge boundaries, and a briefing that cannot read them is a broken briefing. So
``config.toml`` may merge directories into one project::

    [projects]
    notes = ["notes", "sessions", "captures"]

A listed project takes every directory it names; an unlisted top-level directory is a
project of its own, named after itself. A note at the vault root belongs to the special
project ``''``.

Resolution is total and deterministic: any relative path names exactly one project root,
whether or not that project has ever been recorded. ``resolve_project`` writes the row on
demand so the graph never has to special-case "this project does not exist yet".
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from memory.store.db import memory_dir

CONFIG_FILENAME = "config.toml"

# The project standing for vault-root notes and for a vault arranged as one project.
ROOT_PROJECT = ""


@dataclass(frozen=True, slots=True)
class ProjectLayout:
    """How directories in one vault group into projects.

    ``groups`` maps a project name to the vault-relative directory prefixes it owns. The
    mapping is exhaustive over the directories the layout was built from, so
    ``project_for`` never has to consult the database to decide a note's owner.
    """

    groups: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def project_for(self, relative_path: str) -> str:
        """Return the project name owning ``relative_path``.

        The longest matching prefix wins, so a project declared for ``work/api`` keeps
        owning its notes even when a broader project also lists ``work``. A path matching
        nothing falls back to its own first segment, then to the root project.
        """
        cleaned = normalize_relative(relative_path)
        best: str | None = None
        best_length = -1
        for name, prefixes in self.groups.items():
            for prefix in prefixes:
                if _owns(prefix, cleaned) and len(prefix) > best_length:
                    best, best_length = name, len(prefix)
        if best is not None:
            return best
        first = cleaned.split("/", 1)[0] if "/" in cleaned else ""
        return first or ROOT_PROJECT


def normalize_relative(relative_path: str) -> str:
    """Return a vault-relative path with POSIX separators and no leading or trailing slash."""
    return PurePosixPath(str(relative_path).replace("\\", "/")).as_posix().strip("/")


def _owns(prefix: str, cleaned: str) -> bool:
    """Whether ``prefix`` claims ``cleaned``; an empty prefix owns everything."""
    if prefix == ROOT_PROJECT:
        return True
    return cleaned == prefix or cleaned.startswith(f"{prefix}/")


def config_path(vault_root: Path | str) -> Path:
    return memory_dir(Path(vault_root)) / CONFIG_FILENAME


def load_layout(vault_root: Path | str, *, directories: list[str] | None = None) -> ProjectLayout:
    """Build the layout for one vault.

    ``directories`` is the set of top-level directories that actually hold notes. A
    configured project claims only directories that exist, so a stale entry in
    ``config.toml`` cannot invent a project that nothing lives in -- and a directory added
    later is picked up by the default rule without editing the config.
    """
    known = {normalize_relative(name) for name in (directories or []) if normalize_relative(name)}
    groups: dict[str, list[str]] = {}

    path = config_path(vault_root)
    if path.exists():
        try:
            payload = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            # A corrupt config reads as absent for the same reason a corrupt settings file
            # does: the default rule is a valid layout, so corruption must not block
            # indexing. It costs the merge, not the vault.
            payload = {}
        configured = payload.get("projects") or {}
        if isinstance(configured, dict):
            claimed: set[str] = set()
            for name, prefixes in configured.items():
                if not isinstance(prefixes, list):
                    continue
                cleaned = [normalize_relative(str(item)) for item in prefixes]
                kept = [prefix for prefix in cleaned if prefix in known and prefix not in claimed]
                if not kept:
                    continue
                groups[str(name)] = kept
                claimed.update(kept)

    return ProjectLayout(groups={name: tuple(prefixes) for name, prefixes in groups.items()})


def project_root(relative_path: str, layout: ProjectLayout) -> str:
    """Return the directory prefix standing for ``relative_path``'s project."""
    name = layout.project_for(relative_path)
    for prefix in layout.groups.get(name, ()):
        if _owns(prefix, normalize_relative(relative_path)):
            return prefix
    if name == ROOT_PROJECT:
        return ROOT_PROJECT
    return normalize_relative(relative_path).split("/", 1)[0] if "/" in normalize_relative(
        relative_path
    ) else ROOT_PROJECT


def ensure_project(
    connection,  # sqlite3.Connection
    *,
    name: str,
    root_path: str,
    created_at: str,
) -> int:
    """Return the id of the named project, inserting it when it is new."""
    row = connection.execute(
        "SELECT id FROM project WHERE name = ?", (name,)
    ).fetchone()
    if row is not None:
        return int(row["id"])

    # A root_path can only stand for one project. Inserting the same root under a second
    # name would split one directory's notes across two graphs -- and a vault upgraded from
    # before the project dimension already owns the root under the name 'default', so the
    # first notes indexed at the vault root must join it rather than collide with it.
    existing_root = connection.execute(
        "SELECT id FROM project WHERE root_path = ?", (root_path,)
    ).fetchone()
    if existing_root is not None:
        return int(existing_root["id"])

    cursor = connection.execute(
        "INSERT INTO project (name, root_path, created_at) VALUES (?, ?, ?)",
        (name, root_path, created_at),
    )
    return int(cursor.lastrowid)


def project_for_path(
    connection,  # sqlite3.Connection
    relative_path: str,
    layout: ProjectLayout,
    *,
    created_at: str,
) -> int:
    """Return the project id owning ``relative_path``, creating the project when needed."""
    name = layout.project_for(relative_path)
    return ensure_project(
        connection,
        name=name,
        root_path=project_root(relative_path, layout),
        created_at=created_at,
    )


def project_id_by_name(connection, name: str) -> int | None:  # sqlite3.Connection
    """Return the id of an already-recorded project, or None."""
    row = connection.execute("SELECT id FROM project WHERE name = ?", (name,)).fetchone()
    return int(row["id"]) if row is not None else None


def top_level_directories(connection) -> list[str]:  # sqlite3.Connection
    """Return every top-level directory the vault currently indexes a note under."""
    rows = connection.execute("SELECT file_path FROM entity").fetchall()
    directories = set()
    for row in rows:
        cleaned = normalize_relative(row["file_path"])
        if "/" in cleaned:
            directories.add(cleaned.split("/", 1)[0])
    return sorted(directories)


def resolve_project_scope(
    connection,  # sqlite3.Connection
    selector: str | None,
) -> tuple[int, ...] | None:
    """Turn a caller's project selector into the ids a query may read.

    ``None`` means the caller did not scope, so the answer is ``None``: every project.
    A name that matches nothing returns an empty tuple, not ``None`` -- a caller who asked
    for a project must never silently receive the whole vault, which is the failure that
    reads as "the filter did nothing" rather than "that project is empty".

    Matching accepts either the project's name or its root directory, because a note's
    project is named after a directory and callers will reach for whichever they know.
    """
    if selector is None:
        return None
    cleaned = normalize_relative(selector)
    row = connection.execute(
        "SELECT id FROM project WHERE name = ? OR root_path = ?",
        (selector, cleaned),
    ).fetchone()
    if row is not None:
        return (int(row["id"]),)
    return ()