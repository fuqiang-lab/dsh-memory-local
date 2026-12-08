"""Project a note into retrievable rows.

Three kinds of thing are retrievable, and each gets its own row: the note, each of its
observations, and each of its outgoing relations. That granularity is the point -- a
question like "which decision about the cache layer was in force on July 28" has two
different answers inside a *single* note, so note-granular rows cannot express it.

``search_row`` holds the row's identity and its text; ``search_fts`` indexes that text.
The two are kept in lockstep by writing them in one transaction and never updating a row
in place.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

ROW_ENTITY = "entity"
ROW_OBSERVATION = "observation"
ROW_RELATION = "relation"


@dataclass(frozen=True, slots=True)
class SearchRowDraft:
    row_type: str
    ref_id: int
    permalink: str | None
    title: str
    stems: str
    snippet: str
    metadata: dict[str, Any]


def _join(*parts: str | None) -> str:
    return "\n".join(part for part in parts if part and part.strip())


def delete_search_rows(connection: sqlite3.Connection, entity_id: int) -> None:
    """Drop an entity's search rows, including their full-text entries."""
    stale = [
        row["id"]
        for row in connection.execute(
            "SELECT id FROM search_row WHERE entity_id = ?", (entity_id,)
        )
    ]
    for row_id in stale:
        connection.execute("DELETE FROM search_fts WHERE rowid = ?", (row_id,))
    connection.execute("DELETE FROM search_row WHERE entity_id = ?", (entity_id,))


def _drafts(
    connection: sqlite3.Connection, entity_id: int, body: str
) -> list[SearchRowDraft]:
    entity = connection.execute("SELECT * FROM entity WHERE id = ?", (entity_id,)).fetchone()
    if entity is None:
        return []

    entity_metadata = json.loads(entity["metadata"])
    note_type = entity["note_type"]
    tags = entity_metadata.get("tags") or []

    drafts = [
        SearchRowDraft(
            row_type=ROW_ENTITY,
            ref_id=entity["id"],
            permalink=entity["permalink"],
            title=entity["title"],
            stems=_join(
                entity["title"],
                entity["permalink"],
                entity["file_path"],
                note_type,
                " ".join(str(tag) for tag in tags) if isinstance(tags, list) else None,
                body,
            ),
            snippet=body,
            metadata={"note_type": note_type},
        )
    ]

    for observation in connection.execute(
        "SELECT * FROM observation WHERE entity_id = ? ORDER BY ord", (entity_id,)
    ):
        observation_tags = json.loads(observation["tags"])
        drafts.append(
            SearchRowDraft(
                row_type=ROW_OBSERVATION,
                ref_id=observation["id"],
                permalink=f"{entity['permalink']}/o/{observation['id']}"
                if entity["permalink"]
                else None,
                title=f"{observation['category']}: {observation['content'][:80]}",
                stems=_join(
                    observation["category"],
                    observation["content"],
                    observation["context"],
                    " ".join(observation_tags),
                ),
                snippet=observation["content"],
                metadata={
                    "note_type": note_type,
                    "category": observation["category"],
                    "tags": observation_tags,
                },
            )
        )

    for relation in connection.execute(
        """
        SELECT r.*, e.title AS to_title
          FROM relation r
          LEFT JOIN entity e ON e.id = r.to_id
         WHERE r.from_id = ? ORDER BY r.ord
        """,
        (entity_id,),
    ):
        target = relation["to_title"] or relation["to_name"]
        drafts.append(
            SearchRowDraft(
                row_type=ROW_RELATION,
                ref_id=relation["id"],
                permalink=f"{entity['permalink']}/{relation['relation_type']}/"
                f"{relation['to_id'] or relation['to_name']}"
                if entity["permalink"]
                else None,
                title=f"{entity['title']} {relation['relation_type']} {target}",
                stems=_join(
                    entity["title"],
                    relation["relation_type"].replace("_", " "),
                    target,
                    relation["context"],
                ),
                snippet=(
                    f"{entity['title']} {relation['relation_type']} {target}"
                ),
                metadata={
                    "note_type": note_type,
                    "relation_type": relation["relation_type"],
                },
            )
        )

    return drafts


def project_search_rows(
    connection: sqlite3.Connection, entity_id: int, body: str
) -> int:
    """Rebuild one entity's search rows. Returns how many rows were written."""
    stamps = connection.execute(
        "SELECT project_id, created_at, updated_at FROM entity WHERE id = ?", (entity_id,)
    ).fetchone()
    if stamps is None:
        return 0

    delete_search_rows(connection, entity_id)
    written = 0
    for draft in _drafts(connection, entity_id, body):
        cursor = connection.execute(
            """
            INSERT INTO search_row
                (project_id, row_type, ref_id, entity_id, permalink, title, stems, snippet,
                 metadata, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                stamps["project_id"],
                draft.row_type,
                draft.ref_id,
                entity_id,
                draft.permalink,
                draft.title,
                draft.stems,
                draft.snippet,
                json.dumps(draft.metadata, ensure_ascii=False, sort_keys=True),
                stamps["created_at"],
                stamps["updated_at"],
            ),
        )
        # The full-text row shares this id, which is what makes the temporal predicate's
        # `(row_type, ref_id)` join land on the right search row.
        connection.execute(
            "INSERT INTO search_fts (rowid, stems) VALUES (?, ?)",
            (cursor.lastrowid, draft.stems),
        )
        written += 1
    return written
