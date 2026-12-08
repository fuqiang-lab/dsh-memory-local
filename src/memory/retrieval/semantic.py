"""Optional semantic retrieval.

Two independent capabilities must both be present before a vector can be searched: an
embedding model to turn text into numbers, and a vector store to compare them. The store
(`sqlite-vec`) is small; the model (`fastembed`) is a large ONNX stack. Packaging them
together as one optional extra keeps the story simple: either semantic search works, or it
does not, and `--mode hybrid` quietly falls back to keyword search.

Nothing here is imported by the keyword path, so a vault without the extra installed never
loads this module's heavy dependencies.
"""

from __future__ import annotations

import array
import sqlite3
from dataclasses import dataclass
from typing import Protocol, Sequence

from memory.retrieval.chunking import chunk_body
from memory.store.schema import SEMANTIC_SQL

DIMENSIONS_KEY = "semantic_dimensions"


class SemanticUnavailable(RuntimeError):
    """Semantic retrieval was asked for, but its dependencies are not installed."""


class EmbeddingProvider(Protocol):
    """Turns text into unit-ish vectors."""

    dimensions: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class VectorRecord(Protocol):
    entity_id: int
    distance: float


def load_vec_extension(connection: sqlite3.Connection) -> bool:
    """Attach the vector extension to this connection, reporting whether it worked."""
    try:
        import sqlite_vec
    except ImportError:
        return False
    connection.enable_load_extension(True)
    try:
        sqlite_vec.load(connection)
    finally:
        connection.enable_load_extension(False)
    return True


def pack(vector: Sequence[float]) -> bytes:
    """Vectors travel as raw little-endian float32, which the extension reads directly."""
    return array.array("f", vector).tobytes()


@dataclass(frozen=True, slots=True)
class SemanticHit:
    entity_id: int
    similarity: float


class SemanticIndex:
    """Chunk storage plus nearest-neighbour search for one vault."""

    def __init__(self, connection: sqlite3.Connection, provider: EmbeddingProvider) -> None:
        self.connection = connection
        self.provider = provider
        self.dimensions = provider.dimensions
        if not load_vec_extension(connection):
            raise SemanticUnavailable("sqlite-vec is not installed")
        self._ensure_schema()

    @property
    def available(self) -> bool:
        return True

    # --- schema ------------------------------------------------------------------

    def _stored_dimensions(self) -> int | None:
        row = self.connection.execute(
            "SELECT value FROM meta WHERE key = ?", (DIMENSIONS_KEY,)
        ).fetchone()
        return int(row["value"]) if row is not None else None

    def _has_chunk_table(self) -> bool:
        row = self.connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'chunk'"
        ).fetchone()
        return row is not None

    def _ensure_schema(self) -> None:
        stored = self._stored_dimensions()
        if self._has_chunk_table() and stored == self.dimensions:
            return
        # A different width means a different model, which means a different vector space.
        # Comparing across spaces is meaningless, so the projection is dropped and rebuilt
        # rather than mixed with vectors that answer a different question.
        with self.connection:
            self.connection.execute("DROP TABLE IF EXISTS chunk_vec")
            self.connection.execute("DROP TABLE IF EXISTS chunk")
            self.connection.executescript(
                SEMANTIC_SQL.format(dimensions=self.dimensions)
            )
            self.connection.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (DIMENSIONS_KEY, str(self.dimensions)),
            )

    # --- indexing ----------------------------------------------------------------

    def stale_entity_ids(self) -> list[int]:
        """Notes whose chunks do not reflect their current content."""
        rows = self.connection.execute(
            """
            SELECT e.id AS id
              FROM entity e
             WHERE e.checksum IS NOT NULL
               AND NOT EXISTS (
                     SELECT 1 FROM chunk c
                      WHERE c.entity_id = e.id AND c.checksum = e.checksum)
            """
        ).fetchall()
        return [row["id"] for row in rows]

    def index_entity(self, entity_id: int) -> int:
        """Rebuild one note's chunks and vectors. Returns the number of chunks."""
        row = self.connection.execute(
            """
            SELECT e.id, e.project_id, e.permalink, e.checksum, s.snippet AS body
              FROM entity e
              LEFT JOIN search_row s
                     ON s.entity_id = e.id AND s.row_type = 'entity'
             WHERE e.id = ?
            """,
            (entity_id,),
        ).fetchone()
        if row is None or not row["checksum"]:
            return 0

        body = row["body"] or ""
        chunks = chunk_body(body)

        with self.connection:
            existing = [
                item["id"]
                for item in self.connection.execute(
                    "SELECT id FROM chunk WHERE entity_id = ?", (entity_id,)
                )
            ]
            for chunk_id in existing:
                self.connection.execute("DELETE FROM chunk_vec WHERE rowid = ?", (chunk_id,))
            self.connection.execute("DELETE FROM chunk WHERE entity_id = ?", (entity_id,))

            if not chunks:
                return 0

            vectors = self.provider.embed([chunk.text for chunk in chunks])
            for chunk, vector in zip(chunks, vectors):
                cursor = self.connection.execute(
                    "INSERT INTO chunk (project_id, entity_id, ord, text, permalink, checksum) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        row["project_id"],
                        entity_id,
                        chunk.ord,
                        chunk.text,
                        row["permalink"],
                        row["checksum"],
                    ),
                )
                self.connection.execute(
                    "INSERT INTO chunk_vec (rowid, embedding) VALUES (?, ?)",
                    (cursor.lastrowid, pack(vector)),
                )
        return len(chunks)

    def reindex_all(self) -> int:
        """Embed every stale note. Returns the number of chunks written."""
        written = 0
        for entity_id in self.stale_entity_ids():
            written += self.index_entity(entity_id)
        return written

    # --- search ------------------------------------------------------------------

    def search(self, text: str, *, limit: int = 50) -> list[SemanticHit]:
        """Nearest chunks to the query, collapsed to one hit per note."""
        if not text.strip():
            return []
        vector = self.provider.embed([text])[0]
        rows = self.connection.execute(
            """
            SELECT c.entity_id AS entity_id, v.distance AS distance
              FROM chunk_vec v
              JOIN chunk c ON c.id = v.rowid
             WHERE v.embedding MATCH ? AND k = ?
             ORDER BY v.distance
            """,
            (pack(vector), limit),
        ).fetchall()

        best: dict[int, float] = {}
        for row in rows:
            similarity = 1.0 - float(row["distance"])
            entity_id = int(row["entity_id"])
            if entity_id not in best:
                best[entity_id] = similarity
        return [
            SemanticHit(entity_id=entity_id, similarity=similarity)
            for entity_id, similarity in sorted(
                best.items(), key=lambda item: -item[1]
            )
        ]


class FastEmbedProvider:
    """Local embeddings through fastembed's ONNX models.

    Loaded lazily: importing fastembed pulls a large native stack, and a vault that only
    searches by keyword should never pay that cost.
    """

    DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"

    def __init__(self, model_name: str | None = None) -> None:
        from fastembed import TextEmbedding

        self.model_name = model_name or self.DEFAULT_MODEL
        self._model = TextEmbedding(model_name=self.model_name)
        # The width is a property of the model, so it is measured rather than assumed:
        # a wrong guess here would create a vector column that cannot hold its own data.
        self.dimensions = len(next(iter(self._model.embed(["dimension probe"]))))

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[float(value) for value in vector] for vector in self._model.embed(list(texts))]


def detect_provider() -> EmbeddingProvider | None:
    """The default embedding provider, or None when the extra is not installed."""
    try:
        import fastembed  # noqa: F401
    except ImportError:
        return None
    try:
        return FastEmbedProvider()
    except Exception:  # pragma: no cover - model download or platform failure
        return None


def create_semantic_index(
    connection: sqlite3.Connection, provider: EmbeddingProvider | None = None
) -> SemanticIndex | None:
    """Build a semantic index when both halves are available, else report None.

    Returning None rather than raising is the whole point: semantic search is an
    enhancement, and its absence must not become an error the keyword path has to handle.
    """
    if provider is None:
        provider = detect_provider()
        if provider is None:
            return None
    try:
        return SemanticIndex(connection, provider)
    except SemanticUnavailable:
        return None
