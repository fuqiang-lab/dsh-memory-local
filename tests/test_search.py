"""The M2 acceptance case: two contradictory decisions inside one note.

A single note holds two `[decision]` observations that disagree about the cache layer,
each qualified with the window it was in force over, meeting at a July 27 cutover. Both
live in one note on purpose: note-granular filtering cannot distinguish them, so this is
the case that proves the projection reaches individual statements.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from memory.index.project import reindex_vault
from memory.retrieval.query import SearchItemType, SearchQuery
from memory.retrieval.search import search
from memory.store.db import connect, index_path
from memory.temporal import parse_temporal_filter

CUTOVER_NOTE = """\
---
title: Cache Layer
type: decision
---

# Cache Layer

## Observations
- [decision] @effective[2026-06-10,2026-07-27) 缓存层使用 Redis
- [decision] @effective[2026-07-27,) 缓存层使用 Memcached
- [note] 无时态限定的观察记录

## Relations
- depends_on [[Cache Client]]
"""

CLIENT_NOTE = """\
---
title: Cache Client
type: note
---

See [[Cache Layer]] for the decision history.
"""


@pytest.fixture
def indexed(tmp_path: Path):
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "cache-layer.md").write_text(CUTOVER_NOTE, encoding="utf-8")
    (notes / "cache-client.md").write_text(CLIENT_NOTE, encoding="utf-8")
    connection = connect(index_path(tmp_path))
    reindex_vault(connection, tmp_path)
    yield connection
    connection.close()


def contents(hits) -> list[str]:
    return [hit.snippet or "" for hit in hits]


def test_after_the_cutover_only_memcached_is_in_force(indexed):
    query = SearchQuery(
        text="缓存层",
        temporal=parse_temporal_filter(valid_at="2026-07-28", time_kind="effective"),
    )
    found = contents(search(indexed, query))
    assert any("Memcached" in item for item in found), found
    assert not any("Redis" in item for item in found), found


def test_before_the_cutover_only_redis_is_in_force(indexed):
    query = SearchQuery(
        text="缓存层",
        temporal=parse_temporal_filter(valid_at="2026-07-01", time_kind="effective"),
    )
    found = contents(search(indexed, query))
    assert any("Redis" in item for item in found), found
    assert not any("Memcached" in item for item in found), found


def test_the_point_qualifier_answers_the_cutover_like_a_range(indexed):
    # `@effective:2026-07-27` denotes `[2026-07-27,)`, so July 28 must still find it.
    query = SearchQuery(
        text="Memcached",
        temporal=parse_temporal_filter(valid_at="2026-07-28"),
    )
    assert search(indexed, query), "a point qualifier must behave like its range"


def test_without_a_temporal_filter_both_decisions_compete(indexed):
    found = contents(search(indexed, SearchQuery(text="缓存层")))
    assert any("Redis" in item for item in found), found
    assert any("Memcached" in item for item in found), found


def test_an_overlapping_window_returns_both(indexed):
    query = SearchQuery(
        text="缓存层",
        temporal=parse_temporal_filter(valid_overlaps="[2026-06-01,2026-08-01)"),
    )
    found = contents(search(indexed, query))
    assert any("Redis" in item for item in found), found
    assert any("Memcached" in item for item in found), found


def test_undated_statements_are_excluded_from_a_validity_query(indexed):
    # "无时态限定的观察记录" carries no qualifier, so it holds at no authored time.
    query = SearchQuery(
        text="观察记录",
        temporal=parse_temporal_filter(valid_overlaps="[2020-01-01,2030-01-01)"),
    )
    assert search(indexed, query) == []


def test_the_same_statement_is_reachable_without_a_validity_filter(indexed):
    assert search(indexed, SearchQuery(text="观察记录")), "the undated row must still exist"


def test_a_window_that_ends_exactly_at_a_cutover_excludes_the_next_day(indexed):
    # `[2026-06-10,2026-07-27)` does not hold on the 27th: its upper end is exclusive.
    query = SearchQuery(
        text="Redis",
        temporal=parse_temporal_filter(valid_at="2026-07-27", time_kind="effective"),
    )
    assert search(indexed, query) == []


def test_a_validity_query_reaches_statements_not_notes(indexed):
    # The default item type is notes, but a note carries no interval. A time question
    # therefore resolves to the statements that do.
    query = SearchQuery(
        text="缓存层",
        temporal=parse_temporal_filter(valid_at="2026-07-28"),
    )
    hits = search(indexed, query)
    assert hits, "a validity query must not silently answer 'no' because notes lack time"
    assert {hit.row_type for hit in hits} <= {"observation", "relation"}


def test_an_explicit_item_type_is_honored(indexed):
    query = SearchQuery(
        text="缓存层",
        item_types=(SearchItemType.NOTES,),
        temporal=parse_temporal_filter(valid_at="2026-07-28"),
    )
    assert search(indexed, query) == []


def test_time_kind_alone_is_enough(indexed):
    query = SearchQuery(
        text="缓存层", temporal=parse_temporal_filter(time_kind="effective")
    )
    found = contents(search(indexed, query))
    assert len(found) == 2, found


def test_relations_can_be_searched(indexed):
    query = SearchQuery(text="depends", item_types=(SearchItemType.RELATIONS,))
    hits = search(indexed, query)
    assert [hit.row_type for hit in hits] == ["relation"]
    assert hits[0].metadata["relation_type"] == "depends_on"


def test_note_type_filter_narrows_results(indexed):
    assert search(indexed, SearchQuery(text="Cache", note_types=("decision",)))
    assert search(indexed, SearchQuery(text="Cache", note_types=("meeting",))) == []


def test_category_filter_narrows_observations(indexed):
    query = SearchQuery(
        text="缓存层", item_types=(SearchItemType.OBSERVATIONS,), categories=("decision",)
    )
    assert len(search(indexed, query)) == 2

    none = SearchQuery(
        text="缓存层", item_types=(SearchItemType.OBSERVATIONS,), categories=("meeting",)
    )
    assert search(indexed, none) == []


def test_a_two_character_query_still_matches_through_the_like_path(indexed):
    # The trigram tokenizer cannot see fewer than three characters, which is exactly the
    # length of most Chinese terms, so the fallback has to carry them.
    assert search(indexed, SearchQuery(text="缓存")), "short CJK queries must still work"


def test_a_three_character_query_uses_the_index(indexed):
    assert search(indexed, SearchQuery(text="缓存层"))


def test_search_returns_nothing_for_an_absent_term(indexed):
    assert search(indexed, SearchQuery(text="nonexistentterm")) == []


def test_since_filters_out_old_rows(indexed):
    # Everything was just written, so a future-facing floor excludes it all while a past
    # one keeps it.
    assert search(indexed, SearchQuery(text="缓存层", since="2999-01-01T00:00:00Z")) == []
    assert search(indexed, SearchQuery(text="缓存层", since="2020-01-01T00:00:00Z"))


def test_a_malformed_qualifier_warns_but_does_not_block_the_note(tmp_path: Path):
    (tmp_path / "bad.md").write_text(
        "---\ntitle: Bad\n---\n- [fact] @asserted:2026-07-27 still indexable\n",
        encoding="utf-8",
    )
    connection = connect(index_path(tmp_path))
    try:
        result = reindex_vault(connection, tmp_path)
        assert result.created == 1
        assert result.temporal_rows == 0
        assert result.warnings, "the unusable qualifier must be reported, not swallowed"

        # The statement itself is still knowledge and still findable.
        assert search(connection, SearchQuery(text="indexable"))
    finally:
        connection.close()
