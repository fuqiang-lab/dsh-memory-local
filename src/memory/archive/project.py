"""The rolling project digest: current truth, folded roughly once a day.

The day files are a log; `project.md` is a *state*. A migrant reads this one first and only
dips into the log for detail, so this file must stay short and current rather than complete --
which is exactly why it cannot be appended to.

Folding once per local day, not once per merge, is a deliberate trade. Every session merge is
already a model call, and this one re-reads the whole digest; doing it on every turn would pay
that cost for a file whose readers arrive days later. The lag it buys back is real: today's
decisions reach the digest tomorrow. That is affordable because they are already in today's day
file, which a migrant also reads -- the lag costs a second file, not a fact.

Cold start is the exception: the first merge always runs, so a project that lives for one day
still leaves a digest behind.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from memory.archive import document, paths, state
from memory.archive.errors import ArchiveConflict
from memory.vault import atomic_write


@dataclass(frozen=True, slots=True)
class ProjectMergeResult:
    path: Path
    checksum: str | None
    created: bool
    changed: bool
    skipped: bool  # today already folded, or a forced merge that changed nothing
    snapshot: Path | None


def is_due(project: Path | str, day: date) -> bool:
    """Whether the digest still owes this local day a fold."""
    if not paths.project_document(project).exists():
        return True  # bootstrap: a project with no digest is always due
    return state.read_state(project).project_merged_on != day


def merge_project(
    project: Path | str,
    day: date,
    body: str,
    *,
    expected_checksum: str | None = None,
    force: bool = False,
    keep_history: int = paths.KEEP_HISTORY,
) -> ProjectMergeResult:
    """Fold the consolidated digest body into `project.md`, at most once per local day.

    ``body`` is the whole digest, not a delta: the caller decides what is still true, this
    function decides what on disk is allowed to change. ``force`` exists for the settings page
    and for a manual rebuild, not for the merge loop.
    """
    path = paths.project_document(project)
    exists = path.exists()
    if exists:
        current = path.read_text(encoding="utf-8")
    else:
        current = document.empty_project_document(day)
    actual = hashlib.sha256(current.encode("utf-8")).hexdigest() if exists else None

    if not force and exists and not is_due(project, day):
        return ProjectMergeResult(
            path=path,
            checksum=actual,
            created=False,
            changed=False,
            skipped=True,
            snapshot=None,
        )

    if expected_checksum is not None and expected_checksum != actual:
        raise ArchiveConflict(
            f"{path.name} changed since it was read; re-read before folding",
            expected=expected_checksum,
            actual=actual,
        )

    updated = document.touch_modified(document.replace_body(current, body), day)

    if exists and updated == current:
        # Nothing to write, but the day is now folded: recording that is what stops the same
        # no-op merge from being retried all day.
        state.mark_project_merged(project, day)
        return ProjectMergeResult(
            path=path,
            checksum=actual,
            created=False,
            changed=False,
            skipped=True,
            snapshot=None,
        )

    snapshot: Path | None = None
    if exists:
        snapshot = paths.project_snapshot(project, day)
        atomic_write(snapshot, current.encode("utf-8"))
        paths.prune_history(paths.history_dir(project), keep_history)

    atomic_write(path, updated.encode("utf-8"))
    state.mark_project_merged(project, day)
    return ProjectMergeResult(
        path=path,
        checksum=hashlib.sha256(updated.encode("utf-8")).hexdigest(),
        created=not exists,
        changed=True,
        skipped=False,
        snapshot=snapshot,
    )
