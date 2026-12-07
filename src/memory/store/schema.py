"""SQLite schema.

Held as a Python constant rather than a packaged .sql file so the wheel cannot lose it
and so the version lives next to the DDL that defines it.

M2 adds the three projected tables the retrieval path needs: ``search_row`` (what a
search result *is*), ``search_fts`` (the lexical index over it), and ``memory_time``
(the authored validity intervals).
"""

from __future__ import annotations

SCHEMA_VERSION = 2

# --- V1: identity and graph ------------------------------------------------------

CORE_SQL = """
CREATE TABLE entity (
  id          INTEGER PRIMARY KEY,
  external_id TEXT NOT NULL UNIQUE,
  file_path   TEXT NOT NULL UNIQUE,
  permalink   TEXT UNIQUE,
  title       TEXT NOT NULL,
  note_type   TEXT NOT NULL DEFAULT 'note',
  metadata    TEXT NOT NULL DEFAULT '{}',
  checksum    TEXT,
  mtime       REAL,
  size        INTEGER,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);

CREATE INDEX ix_entity_type    ON entity(note_type);
CREATE INDEX ix_entity_updated ON entity(updated_at);

CREATE TABLE observation (
  id        INTEGER PRIMARY KEY,
  entity_id INTEGER NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  ord       INTEGER NOT NULL,
  category  TEXT NOT NULL,
  content   TEXT NOT NULL,
  context   TEXT,
  tags      TEXT NOT NULL DEFAULT '[]',
  UNIQUE(entity_id, ord)
);

CREATE TABLE relation (
  id            INTEGER PRIMARY KEY,
  from_id       INTEGER NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  to_id         INTEGER REFERENCES entity(id) ON DELETE SET NULL,
  to_name       TEXT NOT NULL,
  relation_type TEXT NOT NULL,
  context       TEXT,
  ord           INTEGER NOT NULL
);

CREATE INDEX ix_relation_from       ON relation(from_id);
CREATE INDEX ix_relation_to         ON relation(to_id);
CREATE INDEX ix_relation_unresolved ON relation(to_name) WHERE to_id IS NULL;

CREATE TABLE change_log (
  seq            INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_id      INTEGER NOT NULL,
  operation      TEXT NOT NULL,
  file_path      TEXT NOT NULL,
  prev_file_path TEXT,
  checksum       TEXT,
  source         TEXT NOT NULL,
  at             TEXT NOT NULL
);
"""

# --- V2: retrieval projections ---------------------------------------------------

SEARCH_SQL = """
CREATE TABLE search_row (
  -- AUTOINCREMENT because this id is the rowid of the full-text entry, and a full-text
  -- table cannot participate in a foreign key. Recycled ids would collide with full-text
  -- rows left behind by a deleted note, so they must never be reused.
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  row_type   TEXT NOT NULL,
  ref_id     INTEGER NOT NULL,
  entity_id  INTEGER NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  permalink  TEXT,
  title      TEXT,
  stems      TEXT NOT NULL DEFAULT '',
  snippet    TEXT,
  metadata   TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(row_type, ref_id)
);

CREATE INDEX ix_search_row_entity ON search_row(entity_id);
CREATE INDEX ix_search_row_type   ON search_row(row_type);

CREATE VIRTUAL TABLE search_fts USING fts5(stems, tokenize='trigram');

CREATE TABLE memory_time (
  id              INTEGER PRIMARY KEY,
  source_type     TEXT NOT NULL,
  source_id       INTEGER NOT NULL,
  entity_id       INTEGER NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  time_kind       TEXT NOT NULL,
  range_axis      TEXT NOT NULL,
  lower_value     TEXT,
  upper_value     TEXT,
  lower_inclusive INTEGER NOT NULL DEFAULT 1,
  upper_inclusive INTEGER NOT NULL DEFAULT 0,
  is_empty        INTEGER NOT NULL DEFAULT 0,
  source_text     TEXT NOT NULL
);

CREATE INDEX ix_time_source ON memory_time(source_type, source_id);
CREATE INDEX ix_time_entity ON memory_time(entity_id);
"""

# Semantic search is opt-in and its storage needs the sqlite-vec extension, so its DDL is
# created on demand rather than as part of the base schema. `{dimensions}` is filled from
# the embedding provider: the vector column's width is part of the table definition, which
# is why switching models requires rebuilding this part and nothing else.
SEMANTIC_SQL = """
CREATE TABLE chunk (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_id INTEGER NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  ord      INTEGER NOT NULL,
  text     TEXT NOT NULL,
  permalink TEXT,
  checksum TEXT NOT NULL,
  UNIQUE(entity_id, ord)
);

CREATE INDEX ix_chunk_entity ON chunk(entity_id);

CREATE VIRTUAL TABLE chunk_vec USING vec0(embedding float[{dimensions}] distance_metric=cosine);
"""

SCHEMA_SQL = CORE_SQL + SEARCH_SQL

MIGRATION_1_TO_2_SQL = SEARCH_SQL

META_SQL = """
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""
