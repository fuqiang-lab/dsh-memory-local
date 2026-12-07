"""Where the archive lives inside a project.

Layout is the interface here: a reader that has none of this code finds the archive by
convention alone. So the names are fixed, and everything machine-shaped is dot-prefixed --
`ls` on the archive directory shows a human exactly what a human should read, and nothing
else.
"""

from __future__ import annotations

import os
import re
from datetime import date
from pathlib import Path

ARCHIVE_DIR = Path(".agents") / "memory"
HISTORY_DIR = ".history"
PROJECT_FILE = "project.md"
DAY_SUFFIX = ".md"

# One snapshot per session per day, plus one per day for `project.md`. Count rather than
# age: a project can go quiet for a month and still deserve ten undo steps.
KEEP_HISTORY = 10

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def archive_root(project: Path | str) -> Path:
    return Path(project) / ARCHIVE_DIR


def day_document(project: Path | str, day: date) -> Path:
    """``yyyy-mm-dd.md`` -- every session that started on that local date."""
    return archive_root(project) / f"{day.isoformat()}{DAY_SUFFIX}"


def project_document(project: Path | str) -> Path:
    """The rolling current-truth digest. The only file a migrant has to read."""
    return archive_root(project) / PROJECT_FILE


def history_dir(project: Path | str) -> Path:
    return archive_root(project) / HISTORY_DIR


def pending_path(project: Path | str) -> Path:
    return archive_root(project) / ".pending.jsonl"


def state_path(project: Path | str) -> Path:
    """The merge watermark. Deliberately not a checksum store: the file is the authority,
    so a checksum is read from disk, never remembered."""
    return archive_root(project) / ".state.json"


def session_slug(session_id: str) -> str:
    """A session id that is safe as a filename component.

    Session ids come from the host and have contained ``:`` and ``/``; a snapshot named
    after one must not become a path.
    """
    slug = _UNSAFE.sub("-", session_id.strip()).strip(".-")
    if not slug:
        raise ValueError(f"session id {session_id!r} has no usable characters")
    return slug


def session_snapshot(project: Path | str, day: date, session_id: str) -> Path:
    """``.history/<yyyy-mm-dd>.<sessionId>.md`` -- the previous version of one segment.

    Per session *and* day, so a rewrite overwrites the same file: the undo depth is one
    version per session per day, which is the honest cost of not using version control.
    """
    return history_dir(project) / f"{day.isoformat()}.{session_slug(session_id)}{DAY_SUFFIX}"


def project_snapshot(project: Path | str, day: date) -> Path:
    return history_dir(project) / f"project.{day.isoformat()}{DAY_SUFFIX}"


def prune_history(directory: Path, keep: int = KEEP_HISTORY) -> list[Path]:
    """Drop all but the newest ``keep`` snapshots, and report what went.

    Sorted by modification time, not by name: the mixed naming (``<date>.<session>`` and
    ``project.<date>``) does not sort usefully, and mtime is what "recent undo" means.
    """
    if keep < 0:
        raise ValueError("keep must be zero or greater")
    if not directory.is_dir():
        return []
    entries = [item for item in directory.iterdir() if item.is_file()]
    entries.sort(key=lambda item: item.stat().st_mtime, reverse=True)
    removed: list[Path] = []
    for stale in entries[keep:]:
        os.unlink(stale)
        removed.append(stale)
    return removed
