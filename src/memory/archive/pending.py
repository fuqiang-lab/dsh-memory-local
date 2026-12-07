"""The pending journal: what a turn looked like before anything summarized it.

Consolidation runs on a timer and needs a model, so between the turn ending and the merge
there is a window where the only copy of what happened lives in memory. A closed window, a
killed process, or a sleeping machine would turn that window into permanent loss -- and the
loss would be silent, which is worse.

So every turn is journalled first, deterministically: no model, no network, just the turn's
text on disk. The journal is append-only JSON Lines because the failure that matters is a
process dying mid-write: appending with O_APPEND can lose the tail line, but it cannot
corrupt an earlier one, and a reader skips a line it cannot parse rather than trusting it.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from memory.archive import paths
from memory.vault import atomic_write


@dataclass(frozen=True, slots=True)
class PendingTurn:
    """One un-merged turn, with the day it belongs to pinned at record time.

    The day is recorded rather than derived later: a turn written at 23:59 and merged at
    00:05 belongs to the day the conversation was happening, and re-deriving it from the
    clock would put it in the wrong file.
    """

    session_id: str
    day: str
    recorded_at: str
    text: str

    @classmethod
    def record(cls, session_id: str, text: str, *, day: date | None = None) -> PendingTurn:
        """Stamp a turn with a microsecond timestamp: it is also the merge watermark.

        Second precision would let a turn journalled later in the same second look older than
        the merge that already ran, and the clear step compares these strings.
        """
        moment = datetime.now(UTC)
        return cls(
            session_id=session_id.strip(),
            day=(day or moment.astimezone().date()).isoformat(),
            recorded_at=moment.isoformat(timespec="microseconds"),
            text=text.strip(),
        )

    def to_line(self) -> str:
        return json.dumps(
            {
                "session_id": self.session_id,
                "day": self.day,
                "recorded_at": self.recorded_at,
                "text": self.text,
            },
            ensure_ascii=False,
            sort_keys=True,
        )


def append(project: Path | str, turn: PendingTurn) -> Path:
    """Land one turn on disk and return the journal path.

    Best-effort by contract: an archive that cannot be written must not fail the turn that
    produced it, so callers log and carry on.
    """
    path = paths.pending_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab") as handle:
        handle.write((turn.to_line() + "\n").encode("utf-8"))
        handle.flush()
        os.fsync(handle.fileno())
    return path


def read(project: Path | str, *, session_id: str | None = None) -> list[PendingTurn]:
    """Every readable pending turn, oldest first, optionally for one session."""
    path = paths.pending_path(project)
    if not path.exists():
        return []
    wanted = session_id.strip() if session_id else None
    turns: list[PendingTurn] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            # A half-written tail line after a kill. Skipping beats refusing to merge.
            continue
        if not isinstance(payload, dict):
            continue
        turn = PendingTurn(
            session_id=str(payload.get("session_id") or ""),
            day=str(payload.get("day") or ""),
            recorded_at=str(payload.get("recorded_at") or ""),
            text=str(payload.get("text") or ""),
        )
        if wanted is not None and turn.session_id != wanted:
            continue
        turns.append(turn)
    return turns


def sessions(project: Path | str) -> list[str]:
    """Sessions with unfinished work, in journal order."""
    seen: list[str] = []
    for turn in read(project):
        if turn.session_id and turn.session_id not in seen:
            seen.append(turn.session_id)
    return seen


def summary(project: Path | str) -> list[dict[str, Any]]:
    """One row per session with unfinished work, newest first.

    The settings page needs to show *what* is waiting before it can offer to merge it, and the
    journal is the only place that knows: the day file does not exist until a merge has run.
    """
    rows: dict[str, dict[str, Any]] = {}
    for turn in read(project):
        if not turn.session_id:
            continue
        row = rows.get(turn.session_id)
        if row is None:
            row = {
                "session_id": turn.session_id,
                "day": turn.day,
                "count": 0,
                "last": turn.recorded_at,
            }
            rows[turn.session_id] = row
        row["count"] += 1
        if turn.day:
            row["day"] = turn.day
        if turn.recorded_at > row["last"]:
            row["last"] = turn.recorded_at
    return sorted(rows.values(), key=lambda item: item["last"], reverse=True)


def clear(project: Path | str, session_id: str, *, upto: str | None = None) -> int:
    """Forget one session's pending turns, and report how many were dropped.

    Called only after a merge landed: dropping beforehand would make a failed model call
    lose the turns it failed to merge. The rewrite is atomic and keeps unparsable lines out,
    because they carry nothing a later merge could use.

    ``upto`` is the ``recorded_at`` of the newest turn the merge actually read. Turns
    journalled after that moment were never part of the merge, and a turn recorded while the
    model was thinking would otherwise be dropped without ever being summarized.
    """
    path = paths.pending_path(project)
    if not path.exists():
        return 0
    kept: list[str] = []
    removed = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            owner = str(payload.get("session_id") or "")
            recorded = str(payload.get("recorded_at") or "")
            if owner == session_id.strip() and (upto is None or recorded <= upto):
                removed += 1
                continue
        kept.append(line)
    payload_text = ("\n".join(kept) + "\n") if kept else ""
    atomic_write(path, payload_text.encode("utf-8"))
    return removed
