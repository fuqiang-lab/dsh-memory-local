"""Converge the index onto whatever the files now say.

Humans and agents write to the same files, so a file can change without any tool having
asked for it. Reconciliation is the answer: it never tries to guess what an edit meant, it
re-reads the file and reprojects it. That is why a watch event needs only a path -- the
projection derives everything else from the bytes.

The same functions back three callers: the watcher (a handful of paths), ``mem reindex``
(the whole vault), and ``mem doctor`` (drift reporting, which must not modify anything).
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from memory.index.project import (
    ReindexResult,
    delete_entity,
    iter_markdown_files,
    project_note,
)
from memory.index.resolve import build_target_index, resolve_pending
from memory.markdown.parser import slugify

SKIP_DIRECTORIES = frozenset({".memory", ".git", ".obsidian", "node_modules"})


def vault_relative(vault_root: Path, path: str | Path) -> str | None:
    """Normalize a filesystem path to a vault-relative POSIX path, or reject it.

    Both absolute and vault-relative inputs are accepted. A relative input is joined to the
    vault first -- resolving it against the process working directory would silently place
    every note outside the vault while looking like it worked.

    Rejection is the common case and is not an error: a watcher reports temp files, index
    database writes, and editor lock files, none of which are notes.
    """
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = vault_root / candidate
    try:
        relative = candidate.resolve().relative_to(vault_root.resolve())
    except ValueError:
        return None
    if relative.suffix != ".md":
        return None
    if any(part in SKIP_DIRECTORIES for part in relative.parts):
        return None
    return relative.as_posix()


def reconcile_paths(
    connection: sqlite3.Connection,
    vault_root: Path,
    paths: list[str] | set[str] | tuple[str, ...],
    *,
    trust_stat: bool = True,
) -> ReindexResult:
    """Bring the index in line for the given paths.

    A path that exists is reprojected; a path that is gone is pruned. Paths are handled by
    what the filesystem says now, never by the event that reported them -- an ``added``
    event for a file that has already been deleted should delete, not create.
    """
    index = build_target_index(connection)

    created = updated = unchanged = pruned = 0
    temporal_rows = 0
    warnings: list[str] = []

    for raw in sorted(set(paths)):
        relative = vault_relative(vault_root, raw)
        if relative is None:
            continue

        if (vault_root / relative).exists():
            result = project_note(
                connection,
                vault_root,
                relative,
                source="watch",
                target_index=index,
                trust_stat=trust_stat,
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
        elif delete_entity(connection, relative, source="watch"):
            pruned += 1

    resolved = resolve_pending(connection)

    return ReindexResult(
        scanned=created + updated + unchanged + pruned,
        created=created,
        updated=updated,
        unchanged=unchanged,
        pruned=pruned,
        resolved=resolved,
        temporal_rows=temporal_rows,
        warnings=tuple(warnings),
    )


@dataclass(frozen=True, slots=True)
class DriftReport:
    """Where the index and the files disagree."""

    missing_on_disk: tuple[str, ...] = ()
    not_indexed: tuple[str, ...] = ()
    checksum_mismatch: tuple[str, ...] = ()
    unresolved_relations: int = 0
    search_rows: int = 0
    fts_rows: int = 0
    intervals: int = 0

    @property
    def problems(self) -> int:
        return (
            len(self.missing_on_disk)
            + len(self.not_indexed)
            + len(self.checksum_mismatch)
            + (1 if self.search_rows != self.fts_rows else 0)
        )

    @property
    def is_clean(self) -> bool:
        return self.problems == 0


def detect_drift(
    connection: sqlite3.Connection,
    vault_root: Path,
    *,
    verify: bool = False,
) -> DriftReport:
    """Compare the index against the files.

    ``verify=True`` re-hashes every note. It is the only way to catch a file that changed
    without the index following, which is exactly the drift a watcher exists to prevent --
    so a check that skips it can only prove the index is *populated*, not *correct*.
    """
    on_disk = set(iter_markdown_files(vault_root))
    indexed = {
        row["file_path"]
        for row in connection.execute("SELECT file_path FROM entity").fetchall()
    }

    mismatches: list[str] = []
    if verify:
        for row in connection.execute("SELECT file_path, checksum FROM entity"):
            absolute = vault_root / row["file_path"]
            if not absolute.exists():
                continue
            if hashlib.sha256(absolute.read_bytes()).hexdigest() != row["checksum"]:
                mismatches.append(row["file_path"])

    counts = connection.execute(
        "SELECT (SELECT COUNT(*) FROM search_row) AS rows,"
        "       (SELECT COUNT(*) FROM search_fts) AS fts,"
        "       (SELECT COUNT(*) FROM memory_time) AS intervals"
    ).fetchone()
    dangling = connection.execute(
        "SELECT COUNT(*) FROM relation WHERE to_id IS NULL"
    ).fetchone()[0]

    return DriftReport(
        missing_on_disk=tuple(sorted(indexed - on_disk)),
        not_indexed=tuple(sorted(on_disk - indexed)),
        checksum_mismatch=tuple(sorted(mismatches)),
        unresolved_relations=dangling,
        search_rows=counts["rows"],
        fts_rows=counts["fts"],
        intervals=counts["intervals"],
    )
