"""Project authored validity intervals.

A qualifier that cannot be parsed does not fail the note. The note is still knowledge; it
is the *interval* that is unusable. So the row is skipped and the reason is reported,
rather than one bad line making a whole note unindexable or, worse, being silently read
as an interval nobody wrote.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Iterable

from memory.temporal import TemporalQualifierError, parse_qualifier

SOURCE_OBSERVATION = "observation"
SOURCE_RELATION = "relation"


@dataclass(frozen=True, slots=True)
class QualifiedSource:
    source_type: str
    source_id: int
    qualifier: str | None


def project_temporal_rows(
    connection: sqlite3.Connection,
    entity_id: int,
    sources: Iterable[QualifiedSource],
) -> tuple[int, list[str]]:
    """Rebuild one entity's intervals. Returns (rows written, warnings)."""
    connection.execute("DELETE FROM memory_time WHERE entity_id = ?", (entity_id,))

    # The interval belongs to the note's project, and the note is the only thing that knows
    # it. Reading it here keeps the caller from having to thread a project id through a
    # function whose only job is a time window.
    stamp = connection.execute(
        "SELECT project_id FROM entity WHERE id = ?", (entity_id,)
    ).fetchone()
    if stamp is None:
        return 0, []
    project_id = stamp["project_id"]

    written = 0
    warnings: list[str] = []
    for source in sources:
        if not source.qualifier:
            continue
        try:
            assertion = parse_qualifier(source.qualifier)
        except TemporalQualifierError as error:
            warnings.append(f"{source.source_type} #{source.source_id}: {error}")
            continue

        window = assertion.window
        connection.execute(
            """
            INSERT INTO memory_time
                (project_id, source_type, source_id, entity_id, time_kind, range_axis,
                 lower_value, upper_value, lower_inclusive, upper_inclusive,
                 is_empty, source_text)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                project_id,
                source.source_type,
                source.source_id,
                entity_id,
                assertion.time_kind.value,
                window.axis.value,
                window.lower,
                window.upper,
                1 if window.lower_inclusive else 0,
                1 if window.upper_inclusive else 0,
                1 if window.is_empty else 0,
                assertion.source_text,
            ),
        )
        written += 1
    return written, warnings
