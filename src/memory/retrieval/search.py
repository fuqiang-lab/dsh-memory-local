"""Execute a search.

Three modes share one filter builder, so they can differ in how relevance is decided but
never in what counts as eligible:

* **text** -- full-text over the rows the caller asked for, including single statements;
* **semantic** -- nearest passages, collapsed to one hit per note;
* **hybrid** -- both legs fused by reciprocal rank.

Two paths implement the lexical leg. The full-text index sees three-character sequences, so
it is used when every term is long enough for it; otherwise a LIKE scan runs, because the
trigram tokenizer cannot see a two-character query and most Chinese terms are that short.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from typing import Any, Sequence

from memory.retrieval.fuse import dedupe, reciprocal_rank_fusion
from memory.retrieval.query import (
    QueryError,
    SearchHit,
    SearchItemType,
    SearchMode,
    SearchQuery,
    effective_item_types,
    resolve_mode,
)
from memory.retrieval.temporal_sql import build_temporal_predicate

# The trigram tokenizer indexes three-character sequences; shorter terms match nothing.
TRIGRAM_MINIMUM = 3

# How many candidates each leg contributes before fusion. RRF rewards a key that appears in
# both legs, so the pool must be wider than the page or a result that is second in both
# legs could never overtake one that is first in a single leg.
CANDIDATE_POOL = 50

_SELECT = """
SELECT search_row.row_type AS row_type,
       search_row.ref_id   AS ref_id,
       search_row.entity_id AS entity_id,
       search_row.title   AS title,
       search_row.permalink AS permalink,
       search_row.snippet AS snippet,
       search_row.metadata AS metadata,
       entity.file_path   AS file_path
"""


def _quote_term(term: str) -> str:
    """Quote one term as an FTS phrase, so punctuation cannot become syntax."""
    return '"' + term.replace('"', '""') + '"'


def _scope_conditions(
    query: SearchQuery, item_types: Sequence[SearchItemType], params: dict[str, Any]
) -> list[str]:
    conditions: list[str] = []

    if query.project_ids is not None:
        if not query.project_ids:
            # An explicitly empty scope matches nothing, rather than silently widening to
            # the whole vault: a caller that resolved no projects asked for no results.
            conditions.append("1 = 0")
        else:
            placeholders = ", ".join(
                f":pid_{index}" for index in range(len(query.project_ids))
            )
            for index, project_id in enumerate(query.project_ids):
                params[f"pid_{index}"] = project_id
            conditions.append(f"search_row.project_id IN ({placeholders})")

    row_types = [item.row_type for item in item_types]
    if row_types:
        placeholders = ", ".join(f":rit_{index}" for index in range(len(row_types)))
        for index, row_type in enumerate(row_types):
            params[f"rit_{index}"] = row_type
        conditions.append(f"search_row.row_type IN ({placeholders})")

    if query.note_types:
        placeholders = ", ".join(f":nt_{index}" for index in range(len(query.note_types)))
        for index, note_type in enumerate(query.note_types):
            params[f"nt_{index}"] = note_type
        conditions.append(
            f"json_extract(search_row.metadata, '$.note_type') IN ({placeholders})"
        )

    if query.categories:
        placeholders = ", ".join(f":cat_{index}" for index in range(len(query.categories)))
        for index, category in enumerate(query.categories):
            params[f"cat_{index}"] = category
        conditions.append(
            f"json_extract(search_row.metadata, '$.category') IN ({placeholders})"
        )

    if query.since:
        params["since"] = query.since
        conditions.append("search_row.updated_at >= :since")

    if query.temporal is not None:
        conditions.append(build_temporal_predicate(query.temporal, params))

    return conditions


def _hit(row: sqlite3.Row, score: float | None) -> SearchHit:
    return SearchHit(
        row_type=row["row_type"],
        ref_id=row["ref_id"],
        entity_id=row["entity_id"],
        title=row["title"],
        permalink=row["permalink"],
        file_path=row["file_path"],
        snippet=row["snippet"],
        score=score,
        metadata=json.loads(row["metadata"]),
    )


def _text_search(
    connection: sqlite3.Connection, query: SearchQuery, *, limit: int, offset: int
) -> list[SearchHit]:
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    conditions = _scope_conditions(query, effective_item_types(query), params)
    where = (" AND " + " AND ".join(conditions)) if conditions else ""

    terms = (query.text or "").split()

    if terms and all(len(term) >= TRIGRAM_MINIMUM for term in terms):
        params["match"] = " AND ".join(_quote_term(term) for term in terms)
        sql = (
            f"{_SELECT}, bm25(search_fts) AS score\n"
            "  FROM search_fts\n"
            "  JOIN search_row ON search_row.id = search_fts.rowid\n"
            "  JOIN entity     ON entity.id = search_row.entity_id\n"
            " WHERE search_fts MATCH :match"
            f"{where}\n"
            # bm25 is a negative relevance score: smaller is better.
            " ORDER BY score\n"
            " LIMIT :limit OFFSET :offset"
        )
        rows = connection.execute(sql, params).fetchall()
        return [_hit(row, row["score"]) for row in rows]

    if terms:
        for index, term in enumerate(terms):
            params[f"like_{index}"] = f"%{term}%"
        lexical = " AND ".join(
            f"search_row.stems LIKE :like_{index}" for index in range(len(terms))
        )
        sql = (
            f"{_SELECT}, NULL AS score\n"
            "  FROM search_row\n"
            "  JOIN entity ON entity.id = search_row.entity_id\n"
            f" WHERE {lexical}"
            f"{where}\n"
            " ORDER BY search_row.updated_at DESC\n"
            " LIMIT :limit OFFSET :offset"
        )
        rows = connection.execute(sql, params).fetchall()
        return [_hit(row, None) for row in rows]

    # Filter-only search: the question is "what qualifies", not "what matches".
    sql = (
        f"{_SELECT}, NULL AS score\n"
        "  FROM search_row\n"
        "  JOIN entity ON entity.id = search_row.entity_id\n"
        f" WHERE 1 = 1{where}\n"
        " ORDER BY search_row.updated_at DESC\n"
        " LIMIT :limit OFFSET :offset"
    )
    rows = connection.execute(sql, params).fetchall()
    return [_hit(row, None) for row in rows]


def _allowed_entities(
    connection: sqlite3.Connection, query: SearchQuery, entity_ids: Sequence[int]
) -> set[int]:
    """Which candidate notes survive the filters that apply at note granularity.

    A vector hit names only a note, so it cannot be filtered by observation category. It
    can still be filtered by note type and age, which is what this applies.
    """
    if not entity_ids:
        return set()
    params: dict[str, Any] = {}
    placeholders = ", ".join(f":eid_{index}" for index in range(len(entity_ids)))
    for index, entity_id in enumerate(entity_ids):
        params[f"eid_{index}"] = entity_id
    conditions = [f"id IN ({placeholders})"]

    if query.project_ids is not None:
        if not query.project_ids:
            conditions.append("1 = 0")
        else:
            project_placeholders = ", ".join(
                f":vpid_{index}" for index in range(len(query.project_ids))
            )
            for index, project_id in enumerate(query.project_ids):
                params[f"vpid_{index}"] = project_id
            conditions.append(f"project_id IN ({project_placeholders})")

    if query.note_types:
        types = ", ".join(f":vnt_{index}" for index in range(len(query.note_types)))
        for index, note_type in enumerate(query.note_types):
            params[f"vnt_{index}"] = note_type
        conditions.append(f"note_type IN ({types})")

    if query.since:
        params["vsince"] = query.since
        conditions.append("updated_at >= :vsince")

    rows = connection.execute(
        f"SELECT id FROM entity WHERE {' AND '.join(conditions)}", params
    ).fetchall()
    return {int(row["id"]) for row in rows}


def _load_by_keys(
    connection: sqlite3.Connection, keys: Sequence[tuple[str, int]]
) -> dict[tuple[str, int], SearchHit]:
    """Fetch the search rows named by fused keys."""
    if not keys:
        return {}
    ref_ids = sorted({ref_id for _, ref_id in keys})
    placeholders = ", ".join(f":k_{index}" for index in range(len(ref_ids)))
    params: dict[str, Any] = {
        f"k_{index}": ref_id for index, ref_id in enumerate(ref_ids)
    }
    rows = connection.execute(
        f"{_SELECT}, NULL AS score\n"
        "  FROM search_row\n"
        "  JOIN entity ON entity.id = search_row.entity_id\n"
        f" WHERE search_row.row_type = 'entity' AND search_row.ref_id IN ({placeholders})",
        params,
    ).fetchall()
    found = {(row["row_type"], int(row["ref_id"])): _hit(row, None) for row in rows}
    return {key: found[key] for key in keys if key in found}


def _ranked_search(
    connection: sqlite3.Connection, query: SearchQuery, semantic: Any, mode: SearchMode
) -> list[SearchHit]:
    pool = max(query.limit + query.offset, CANDIDATE_POOL)
    note_query = replace(query, item_types=(SearchItemType.NOTES,))

    rankings: list[list[tuple[str, int]]] = []

    if mode is SearchMode.HYBRID:
        fts_hits = _text_search(connection, note_query, limit=pool, offset=0)
        rankings.append(dedupe([("entity", hit.ref_id) for hit in fts_hits]))

    if query.text:
        candidates = semantic.search(query.text, limit=pool * 4)
        allowed = _allowed_entities(
            connection, query, [hit.entity_id for hit in candidates]
        )
        rankings.append(
            [("entity", hit.entity_id) for hit in candidates if hit.entity_id in allowed]
        )

    fused = reciprocal_rank_fusion(rankings)
    window = fused[query.offset : query.offset + query.limit]
    loaded = _load_by_keys(connection, [key for key, _ in window])

    hits: list[SearchHit] = []
    for key, score in window:
        hit = loaded.get(key)
        if hit is not None:
            hits.append(replace(hit, score=score))
    return hits


def search(
    connection: sqlite3.Connection,
    query: SearchQuery,
    *,
    semantic: Any = None,
) -> list[SearchHit]:
    """Run a search. Results are ordered best-first."""
    available = semantic is not None and getattr(semantic, "available", False)
    mode = resolve_mode(query.mode, available)

    if mode is not SearchMode.TEXT and query.temporal is not None:
        raise QueryError(
            "a validity-time filter is a statement-level question, but "
            f"{mode.value} search ranks whole notes; use mode='text' with a temporal filter"
        )

    if mode is SearchMode.TEXT:
        return _text_search(connection, query, limit=query.limit, offset=query.offset)
    return _ranked_search(connection, query, semantic, mode)
