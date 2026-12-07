"""The merge watermark: the one question the files cannot answer themselves.

Checksums are not state any more -- the file is the authority, so a checksum is read from
disk on every merge. What disk cannot answer is "did `project.md` already fold in today?",
and that single fact lives here.

Being deletable is part of the contract, so a missing or corrupt file is read as "nothing has
merged yet". The worst case is one extra digest merge; refusing to merge because the
watermark is unreadable would let a corruptable side file block the archive forever.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from memory.archive import paths
from memory.vault import atomic_write

_WATERMARK = "project_merged_on"


@dataclass(frozen=True, slots=True)
class ArchiveState:
    project_merged_on: date | None = None


def read_state(project: Path | str) -> ArchiveState:
    path = paths.state_path(project)
    if not path.exists():
        return ArchiveState()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ArchiveState()
    if not isinstance(payload, dict):
        return ArchiveState()
    raw = payload.get(_WATERMARK)
    if not isinstance(raw, str) or not raw.strip():
        return ArchiveState()
    try:
        return ArchiveState(project_merged_on=date.fromisoformat(raw.strip()))
    except ValueError:
        return ArchiveState()


def write_state(project: Path | str, state: ArchiveState) -> Path:
    payload = (
        {}
        if state.project_merged_on is None
        else {_WATERMARK: state.project_merged_on.isoformat()}
    )
    path = paths.state_path(project)
    atomic_write(path, (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8"))
    return path


def mark_project_merged(project: Path | str, day: date) -> Path:
    return write_state(project, ArchiveState(project_merged_on=day))
