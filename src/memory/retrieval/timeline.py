"""The recent-activity surface.

Built from the change journal rather than from note timestamps, because the journal records
*changes* while a note only records its final state: three edits show as one timestamp but
three journal rows. This is a presentation over the journal, not a second source of truth.
"""

from __future__ import annotations

import sqlite3

OPERATIONS = ("created", "updated", "moved", "deleted")


def recent_changes(
    connection: sqlite3.Connection,
    *,
    since: str | None = None,
    limit: int = 50,
    operations: tuple[str, ...] | None = None,
    entity_id: int | None = None,
    project_ids: tuple[int, ...] | None = None,
) -> list[dict]:
    """Newest changes first.

    A deleted note has no entity row left to join, so its permalink and title come from the
    journal itself where available; the feed still reports that something was removed.

    ``project_ids`` limits the feed to those projects. The journal carries ``project_id``
    directly, so a project's history survives every note in it being deleted -- joining
    through ``entity`` alone would silently drop those rows.
    """
    conditions: list[str] = []
    params: dict[str, object] = {"limit": limit}

    if project_ids is not None:
        if not project_ids:
            conditions.append("1 = 0")
        else:
            placeholders = ", ".join(f":pid_{index}" for index in range(len(project_ids)))
            for index, project_id in enumerate(project_ids):
                params[f"pid_{index}"] = project_id
            conditions.append(f"c.project_id IN ({placeholders})")

    if since is not None:
        conditions.append("c.at >= :since")
        params["since"] = since

    if operations:
        placeholders = ", ".join(f":op_{index}" for index in range(len(operations)))
        for index, operation in enumerate(operations):
            params[f"op_{index}"] = operation
        conditions.append(f"c.operation IN ({placeholders})")

    if entity_id is not None:
        conditions.append("c.entity_id = :entity_id")
        params["entity_id"] = entity_id

    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    rows = connection.execute(
        f"""
        SELECT c.seq AS seq, c.operation AS operation, c.file_path AS file_path,
               c.prev_file_path AS prev_file_path, c.source AS source, c.at AS at,
               e.permalink AS permalink, e.title AS title
          FROM change_log c
          LEFT JOIN entity e ON e.id = c.entity_id
         {where}
         ORDER BY c.seq DESC
         LIMIT :limit
        """,
        params,
    ).fetchall()

    return [
        {
            "seq": row["seq"],
            "operation": row["operation"],
            "file_path": row["file_path"],
            "previous_file_path": row["prev_file_path"],
            "source": row["source"],
            "at": row["at"],
            "permalink": row["permalink"],
            "title": row["title"],
        }
        for row in rows
    ]
