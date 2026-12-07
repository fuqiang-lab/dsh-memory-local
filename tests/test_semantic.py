"""Semantic and hybrid retrieval, tested without an embedding model.

`fastembed` is a large optional dependency, and a test suite that needed it would make the
default install untestable. So the embedder is injected: a small vocabulary-based provider
produces deterministic vectors, which exercises chunking, the vector store, fusion, and
ranking for real while costing nothing to install.

Vector *storage* does need sqlite-vec, so those tests skip when it is absent.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from memory.index.project import reindex_vault
from memory.retrieval.query import (
    QueryError,
    SearchItemType,
    SearchMode,
    SearchQuery,
    resolve_mode,
)
from memory.retrieval.search import search
from memory.store.db import connect, index_path

sqlite_vec = pytest.importorskip(
    "sqlite_vec", reason="vector storage requires the optional sqlite-vec package"
)

from memory.retrieval.semantic import SemanticIndex, SemanticUnavailable  # noqa: E402

# A deliberately tiny vocabulary: enough to make "about caching" and "about queues"
# genuinely different directions, so ranking is meaningful rather than noise.
VOCABULARY = ("cache", "queue", "redis", "memcached", "rabbitmq")


class FakeProvider:
    """Deterministic bag-of-words embeddings."""

    dimensions = len(VOCABULARY)

    def embed(self, texts):
        vectors = []
        for text in texts:
            lowered = text.lower()
            vector = [float(lowered.count(term)) for term in VOCABULARY]
            norm = math.sqrt(sum(value * value for value in vector)) or 1.0
            vectors.append([value / norm for value in vector])
        return vectors


class Unavailable:
    """Stands in for a vault without the semantic extra installed."""

    available = False

    def search(self, text, *, limit=50):  # pragma: no cover - never called
        raise AssertionError("unavailable semantic search must not be queried")


CACHE_NOTE = """\
---
title: Cache Layer
type: decision
---

## Observations
- [decision] redis is the cache layer
"""

QUEUE_NOTE = """\
---
title: Queue Layer
type: decision
---

## Observations
- [decision] rabbitmq is the queue backend
"""


@pytest.fixture
def indexed(tmp_path: Path):
    (tmp_path / "cache.md").write_text(CACHE_NOTE, encoding="utf-8")
    (tmp_path / "queue.md").write_text(QUEUE_NOTE, encoding="utf-8")
    connection = connect(index_path(tmp_path))
    reindex_vault(connection, tmp_path)
    yield connection
    connection.close()


@pytest.fixture
def semantic(indexed):
    return SemanticIndex(indexed, FakeProvider())


def titles(hits) -> list[str]:
    return [hit.title or "" for hit in hits]


# --- degradation -----------------------------------------------------------------


def test_a_text_query_never_needs_the_semantic_extra(indexed):
    hits = search(indexed, SearchQuery(text="redis"))
    assert hits


def test_hybrid_without_the_extra_behaves_as_text(indexed):
    requested = SearchMode.HYBRID
    assert resolve_mode(requested, semantic_available=False) is SearchMode.TEXT

    hits = search(indexed, SearchQuery(text="redis", mode=requested), semantic=Unavailable())
    assert hits, "degrading must still answer"


def test_hybrid_with_the_extra_keeps_the_requested_mode():
    assert resolve_mode(SearchMode.HYBRID, semantic_available=True) is SearchMode.HYBRID
    assert resolve_mode(SearchMode.TEXT, semantic_available=True) is SearchMode.TEXT


def test_a_temporal_filter_cannot_combine_with_semantic_ranking(indexed):
    from memory.temporal import parse_temporal_filter

    query = SearchQuery(
        text="redis",
        mode=SearchMode.HYBRID,
        temporal=parse_temporal_filter(valid_at="2026-07-28"),
    )
    with pytest.raises(QueryError, match="statement-level"):
        search(indexed, query, semantic=SemanticIndex(indexed, FakeProvider()))


# --- storage ---------------------------------------------------------------------


def test_indexing_writes_chunks_and_vectors(indexed, semantic):
    written = semantic.reindex_all()
    assert written >= 2
    assert indexed.execute("SELECT COUNT(*) FROM chunk").fetchone()[0] >= 2
    assert indexed.execute("SELECT COUNT(*) FROM chunk_vec").fetchone()[0] >= 2


def test_everything_is_stale_before_indexing(indexed, semantic):
    stale = semantic.stale_entity_ids()
    assert len(stale) == 2
    semantic.reindex_all()
    assert semantic.stale_entity_ids() == []


def test_reindexing_does_not_duplicate_chunks(indexed, semantic):
    first = semantic.reindex_all()
    second = semantic.reindex_all()
    assert first >= 2
    assert second == 0, "already-current notes must not be re-embedded"


def test_editing_a_note_makes_it_stale_again(indexed, semantic, tmp_path):
    semantic.reindex_all()
    (tmp_path / "cache.md").write_text(
        CACHE_NOTE.replace("redis is the cache layer", "memcached is the cache layer"),
        encoding="utf-8",
    )
    reindex_vault(indexed, tmp_path)

    assert len(semantic.stale_entity_ids()) == 1


def test_a_missing_extension_is_reported_not_crashed(monkeypatch):
    def deny(connection):
        return False

    monkeypatch.setattr("memory.retrieval.semantic.load_vec_extension", deny)
    connection = connect(Path(":memory:"))
    try:
        with pytest.raises(SemanticUnavailable):
            SemanticIndex(connection, FakeProvider())
    finally:
        connection.close()


# --- retrieval -------------------------------------------------------------------


def test_semantic_search_finds_the_note_about_the_query_topic(indexed, semantic):
    semantic.reindex_all()
    hits = semantic.search("cache redis", limit=10)
    assert hits
    top = indexed.execute(
        "SELECT file_path FROM entity WHERE id = ?", (hits[0].entity_id,)
    ).fetchone()[0]
    assert top == "cache.md"


def test_semantic_mode_returns_the_nearer_note_first(indexed, semantic):
    semantic.reindex_all()
    hits = search(
        indexed, SearchQuery(text="queue rabbitmq", mode=SearchMode.SEMANTIC), semantic=semantic
    )
    assert titles(hits)[0] == "Queue Layer"


def test_semantic_mode_ranks_notes_not_statements(indexed, semantic):
    semantic.reindex_all()
    hits = search(
        indexed, SearchQuery(text="cache redis", mode=SearchMode.SEMANTIC), semantic=semantic
    )
    assert {hit.row_type for hit in hits} == {"entity"}


def test_hybrid_surfaces_a_keyword_only_match(indexed, semantic):
    semantic.reindex_all()
    # "decision" appears in the text index but carries almost no semantic signal.
    hits = search(
        indexed, SearchQuery(text="decision redis", mode=SearchMode.HYBRID), semantic=semantic
    )
    assert hits
    assert all(hit.row_type == "entity" for hit in hits)


def test_hybrid_with_an_empty_index_still_answers_from_text(indexed):
    # No vectors were built at all: the fused result must come from the keyword leg.
    hits = search(
        indexed,
        SearchQuery(text="rabbitmq", mode=SearchMode.HYBRID),
        semantic=SemanticIndex(indexed, FakeProvider()),
    )
    assert hits


def test_note_type_filter_applies_to_the_semantic_leg(indexed, semantic):
    semantic.reindex_all()
    hits = search(
        indexed,
        SearchQuery(
            text="cache redis", mode=SearchMode.SEMANTIC, note_types=("meeting",)
        ),
        semantic=semantic,
    )
    assert hits == []


def test_a_query_with_no_text_returns_nothing_in_semantic_mode(indexed, semantic):
    semantic.reindex_all()
    hits = search(
        indexed, SearchQuery(text=None, mode=SearchMode.SEMANTIC), semantic=semantic
    )
    assert hits == []


def test_changing_the_embedding_width_rebuilds_the_projection(indexed):
    narrow = SemanticIndex(indexed, FakeProvider())
    narrow.reindex_all()
    assert indexed.execute("SELECT COUNT(*) FROM chunk").fetchone()[0] > 0

    class WideProvider(FakeProvider):
        dimensions = len(VOCABULARY) + 2

        def embed(self, texts):
            return [vector + [0.0, 0.0] for vector in super().embed(texts)]

    widened = SemanticIndex(indexed, WideProvider())
    assert indexed.execute("SELECT COUNT(*) FROM chunk").fetchone()[0] == 0
    assert widened.dimensions == len(VOCABULARY) + 2
