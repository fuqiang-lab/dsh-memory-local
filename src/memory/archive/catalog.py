"""What the archive already holds, per session.

The pending journal only knows about work that is *waiting*. Once a merge lands, a session
exists as a segment in a day document and nothing points at it any more -- so a repair (a bad
merge, a prompt that changed, a truncated answer) has no way to name the session it wants to
redo.

This module is that missing index: the day documents, the sessions inside them, and how much
is still pending for each. It reads the archive directly and never the SQLite index: the
archive is not indexed on purpose, and a repair path must not create the coupling DESIGN §14
rules out.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

from memory.archive import paths, pending
from memory.markdown.sections import scan_sections

_DAY_NAME = re.compile(r"^(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})\.md$")


def day_documents(project: Path | str) -> list[tuple[date, Path]]:
    """Every day document in the archive, oldest first."""
    root = paths.archive_root(project)
    if not root.is_dir():
        return []
    found: list[tuple[date, Path]] = []
    for item in root.iterdir():
        match = _DAY_NAME.match(item.name)
        if not item.is_file() or match is None:
            continue
        try:
            day = date(int(match["year"]), int(match["month"]), int(match["day"]))
        except ValueError:
            continue
        found.append((day, item))
    return sorted(found)


def _segment_titles(text: str) -> list[str]:
    """Level-1 headings are session segments; anything deeper belongs to one of them."""
    return [
        section.title.strip()
        for section in scan_sections(text)
        if section.level == 1 and section.title.strip()
    ]


def sessions(project: Path | str) -> list[dict[str, Any]]:
    """One row per session the archive or the journal knows about, newest first.

    A row appears when the session has a merged segment, pending turns, or both. ``pending`` is
    what a merge would consume; a row with ``pending: 0`` is still listed, because re-merging an
    existing segment on purpose is the repair path and it needs to name that session.
    """
    waiting = {row["session_id"]: row for row in pending.summary(project)}
    rows: dict[tuple[str, str], dict[str, Any]] = {}

    for day, path in day_documents(project):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for title in _segment_titles(text):
            rows[(title, day.isoformat())] = {
                "session_id": title,
                "day": day.isoformat(),
                "merged": True,
                "pending": 0,
                "last": day.isoformat(),
            }

    for session_id, row in waiting.items():
        key = (session_id, str(row["day"]))
        existing = rows.get(key)
        if existing is None:
            rows[key] = {
                "session_id": session_id,
                "day": str(row["day"]),
                "merged": False,
                "pending": int(row["count"]),
                "last": str(row["last"]),
            }
        else:
            existing["pending"] = int(row["count"])
            existing["last"] = max(str(existing["last"]), str(row["last"]))

    ordered = sorted(
        rows.values(),
        key=lambda item: (str(item["day"]), str(item["last"])),
        reverse=True,
    )
    return ordered
