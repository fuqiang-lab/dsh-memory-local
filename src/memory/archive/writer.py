"""The archive write path: guard, snapshot, splice, land.

The order is the design. Consolidation is a *lossy* rewrite -- it deletes decisions that no
longer hold -- so the previous version has to be on disk before the new one can be, and the
new one has to be landed atomically so a reader never sees half a merge. Undo here is not a
feature layered on top; with no version control behind the archive, `.history` is the only
thing standing between a bad model call and a permanently wrong project record.

A merge that changes nothing writes nothing. That is what makes re-entry cheap and keeps the
journal of history free of snapshots nobody needs.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from memory.archive import document, paths
from memory.archive.errors import ArchiveConflict
from memory.vault import atomic_write


@dataclass(frozen=True, slots=True)
class MergeResult:
    path: Path
    checksum: str
    created: bool
    changed: bool
    snapshot: Path | None


def merge_session(
    project: Path | str,
    day: date,
    session_id: str,
    body: str,
    *,
    expected_checksum: str | None = None,
    keep_history: int = paths.KEEP_HISTORY,
) -> MergeResult:
    """Replace one session's segment in that day's document.

    ``body`` is the *whole* consolidated segment, not a delta: the caller owns the judgement
    of what is still true, and this function owns not damaging anything else.

    ``expected_checksum`` is the same optimistic guard the vault uses. A caller that read the
    file passes the checksum it read; if someone edited the archive by hand in the meantime,
    the merge is refused rather than merged over -- a human's edit is not stale context.
    """
    path = paths.day_document(project, day)
    exists = path.exists()
    current = path.read_text(encoding="utf-8") if exists else document.empty_day_document(day)
    actual = hashlib.sha256(current.encode("utf-8")).hexdigest() if exists else None

    if expected_checksum is not None and expected_checksum != actual:
        raise ArchiveConflict(
            f"{path.name} changed since it was read; re-read before merging",
            expected=expected_checksum,
            actual=actual,
        )

    previous = document.find_segment(current, session_id)
    updated = document.touch_modified(
        document.replace_segment(current, session_id, body), day
    )

    if exists and updated == current:
        return MergeResult(
            path=path, checksum=actual or "", created=False, changed=False, snapshot=None
        )

    snapshot: Path | None = None
    if previous is not None:
        snapshot = paths.session_snapshot(project, day, session_id)
        previous_bytes = current[previous.start_offset : previous.end_offset].encode("utf-8")
        atomic_write(snapshot, previous_bytes)
        paths.prune_history(paths.history_dir(project), keep_history)

    atomic_write(path, updated.encode("utf-8"))
    return MergeResult(
        path=path,
        checksum=hashlib.sha256(updated.encode("utf-8")).hexdigest(),
        created=not exists,
        changed=True,
        snapshot=snapshot,
    )


def segment_checksum(project: Path | str, day: date) -> str | None:
    """The day document's checksum as it is on disk, or None when there is no document."""
    path = paths.day_document(project, day)
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()
