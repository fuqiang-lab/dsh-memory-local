"""SQL for the validity-time predicate.

The predicate is a **non-correlated** subquery, and that shape is load-bearing rather than
stylistic. SQLite's full-text search emits an OR of per-column MATCH predicates; adding a
correlated EXISTS to the same WHERE clause makes SQLite refuse the whole statement
("unable to use function MATCH in the requested context"). A non-correlated IN is
evaluated on its own and composes with the FTS shape while leaving bm25 ranking intact.

Two facts make the comparison simple:

* every bound is already a fixed-width canonical lexeme, so ``<`` on a text column *is* a
  chronological comparison and no typed date bind is needed;
* the window's inclusivity is known while the SQL is built, and the stored inclusivity is
  a boolean column, so both fold into the SQL text.

Two intervals overlap exactly when neither lies entirely before the other. That single
rule serves both ``valid_at`` and ``valid_overlaps``, because asking about one point is
the same question asked of the degenerate closed range ``[p,p]`` -- one implementation,
so the two can never drift apart.
"""

from __future__ import annotations

from typing import Any

from memory.temporal import TemporalFilter, TemporalWindow

TIME_TABLE = "memory_time"

# Nothing matches, and no subquery needs to run to prove it.
MATCHES_NOTHING = "1 = 0"


def _not_source_ends_before_window(window: TemporalWindow) -> str | None:
    """Reject stored intervals that finish before the queried window begins."""
    if window.lower is None:
        return None
    clauses = [
        f"{TIME_TABLE}.upper_value IS NULL",
        f"{TIME_TABLE}.upper_value > :tq_lower",
    ]
    if window.lower_inclusive:
        # The window owns its lower endpoint, so a stored interval closing exactly there
        # still shares that point with it.
        clauses.append(
            f"({TIME_TABLE}.upper_value = :tq_lower AND {TIME_TABLE}.upper_inclusive)"
        )
    return f"({' OR '.join(clauses)})"


def _not_window_ends_before_source(window: TemporalWindow) -> str | None:
    """The mirror image; ``None`` when the window is unbounded above."""
    if window.upper is None:
        return None
    clauses = [
        f"{TIME_TABLE}.lower_value IS NULL",
        f"{TIME_TABLE}.lower_value < :tq_upper",
    ]
    if window.upper_inclusive:
        clauses.append(
            f"({TIME_TABLE}.lower_value = :tq_upper AND {TIME_TABLE}.lower_inclusive)"
        )
    return f"({' OR '.join(clauses)})"


def build_temporal_predicate(
    temporal: TemporalFilter, params: dict[str, Any]
) -> str:
    """Build the WHERE fragment restricting search rows by authored validity time."""
    window = temporal.window
    if window is not None and window.is_empty:
        # An empty window contains no points, so nothing overlaps it -- not even itself.
        return MATCHES_NOTHING

    conditions: list[str] = []

    if temporal.kind is not None:
        params["tq_kind"] = temporal.kind.value
        conditions.append(f"{TIME_TABLE}.time_kind = :tq_kind")

    if window is not None:
        # Dates and instants are different axes: a date query must not match an instant
        # interval, or the reverse. Comparing across them would invent a time of day.
        params["tq_axis"] = window.axis.value
        conditions.append(f"{TIME_TABLE}.range_axis = :tq_axis")
        # An empty stored interval holds no point, so it overlaps nothing.
        conditions.append(f"NOT {TIME_TABLE}.is_empty")

        if window.lower is not None:
            params["tq_lower"] = window.lower
        if window.upper is not None:
            params["tq_upper"] = window.upper

        conditions.extend(
            clause
            for clause in (
                _not_source_ends_before_window(window),
                _not_window_ends_before_source(window),
            )
            if clause is not None
        )

    where_clause = "\n     AND ".join(conditions)
    return (
        "(search_row.row_type, search_row.ref_id) IN (\n"
        f"  SELECT {TIME_TABLE}.source_type, {TIME_TABLE}.source_id\n"
        f"    FROM {TIME_TABLE}\n"
        f"   WHERE {where_clause})"
    )
