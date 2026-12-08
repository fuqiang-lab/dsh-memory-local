"""SQLite schema.

Held as a Python constant rather than a packaged .sql file so the wheel cannot lose it
and so the version lives next to the DDL that defines it.

M2 adds the three projected tables the retrieval path needs: ``search_row`` (what a
search result *is*), ``search_fts`` (the lexical index over it), and ``memory_time``
(the authored validity intervals).

M3 adds the project dimension basic-memory carries. A vault holds several projects, each
identified by the top-level directory its notes live under, and the graph closes inside one
project: an entity, the observations and relations it owns, and the edges those resolve to
all belong to the same project. ``file_path`` stays vault-relative and globally unique, so
a note has exactly one address; ``project_id`` is what decides which notes it can see.
"""

from __future__ import annotations

SCHEMA_VERSION = 3

# --- V1: identity and graph ------------------------------------------------------

# The project dimension is declared first because everything else references it. A project
# is named by the vault-relative directory prefix its notes share: 'notes', 'work/api', or
# '' for a vault whose notes sit at the root.
PROJECT_SQL = """
CREATE TABLE project (
  id        INTEGER PRIMARY KEY,
  name      TEXT NOT NULL UNIQUE,
  root_path TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);
"""

CORE_SQL = """
CREATE TABLE entity (
  id          INTEGER PRIMARY KEY,
  project_id  INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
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
CREATE INDEX ix_entity_project ON entity(project_id);

CREATE TABLE observation (
  id        INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  entity_id INTEGER NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  ord       INTEGER NOT NULL,
  category  TEXT NOT NULL,
  content   TEXT NOT NULL,
  context   TEXT,
  tags      TEXT NOT NULL DEFAULT '[]',
  UNIQUE(entity_id, ord)
);

CREATE INDEX ix_observation_entity ON observation(project_id, entity_id);

CREATE TABLE relation (
  id            INTEGER PRIMARY KEY,
  project_id    INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  from_id       INTEGER NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  to_id         INTEGER REFERENCES entity(id) ON DELETE SET NULL,
  to_name       TEXT NOT NULL,
  relation_type TEXT NOT NULL,
  context       TEXT,
  ord           INTEGER NOT NULL
);

CREATE INDEX ix_relation_from       ON relation(from_id);
CREATE INDEX ix_relation_to         ON relation(to_id);
CREATE INDEX ix_relation_unresolved ON relation(project_id, to_name) WHERE to_id IS NULL;

CREATE TABLE change_log (
  seq            INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id     INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  entity_id      INTEGER NOT NULL,
  operation      TEXT NOT NULL,
  file_path      TEXT NOT NULL,
  prev_file_path TEXT,
  checksum       TEXT,
  source         TEXT NOT NULL,
  at             TEXT NOT NULL
);

CREATE INDEX ix_change_log_project ON change_log(project_id, seq);
"""

# --- V2: retrieval projections ---------------------------------------------------

SEARCH_SQL = """
CREATE TABLE search_row (
  -- AUTOINCREMENT because this id is the rowid of the full-text entry, and a full-text
  -- table cannot participate in a foreign key. Recycled ids would collide with full-text
  -- rows left behind by a deleted note, so they must never be reused.
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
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

CREATE INDEX ix_search_row_entity  ON search_row(entity_id);
CREATE INDEX ix_search_row_type    ON search_row(row_type);
CREATE INDEX ix_search_row_project ON search_row(project_id);

CREATE VIRTUAL TABLE search_fts USING fts5(stems, tokenize='trigram');

CREATE TABLE memory_time (
  id              INTEGER PRIMARY KEY,
  project_id      INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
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

CREATE INDEX ix_time_source  ON memory_time(source_type, source_id);
CREATE INDEX ix_time_entity  ON memory_time(entity_id);
CREATE INDEX ix_time_project ON memory_time(project_id);
"""

# Semantic search is opt-in and its storage needs the sqlite-vec extension, so its DDL is
# created on demand rather than as part of the base schema. `{dimensions}` is filled from
# the embedding provider: the vector column's width is part of the table definition, which
# is why switching models requires rebuilding this part and nothing else.
SEMANTIC_SQL = """
CREATE TABLE chunk (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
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

SCHEMA_SQL = PROJECT_SQL + CORE_SQL + SEARCH_SQL

MIGRATION_1_TO_2_SQL = SEARCH_SQL

# --- V3: the project dimension ---------------------------------------------------

# SQLite cannot add a NOT NULL column with a foreign key to an existing table, so the
# upgrade rebuilds each table. Rebuilding is affordable here because the graph is a
# projection: the migration creates one project standing for the whole vault, assigns every
# existing row to it, and `ensure_schema` then clears the derived tables so the next reindex
# refills them under the new project rules.
MIGRATION_2_TO_3_SQL = """
PRAGMA foreign_keys = OFF;

CREATE TABLE project (
  id        INTEGER PRIMARY KEY,
  name      TEXT NOT NULL UNIQUE,
  root_path TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);

INSERT INTO project (id, name, root_path, created_at)
VALUES (1, 'default', '', '2026-01-01T00:00:00.000000Z');

-- entity ---------------------------------------------------------------------------
CREATE TABLE entity_v3 (
  id          INTEGER PRIMARY KEY,
  project_id  INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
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
INSERT INTO entity_v3 (id, project_id, external_id, file_path, permalink, title, note_type,
                       metadata, checksum, mtime, size, created_at, updated_at)
SELECT id, 1, external_id, file_path, permalink, title, note_type, metadata, checksum,
       mtime, size, created_at, updated_at FROM entity;
DROP TABLE entity;
ALTER TABLE entity_v3 RENAME TO entity;
CREATE INDEX ix_entity_type    ON entity(note_type);
CREATE INDEX ix_entity_updated ON entity(updated_at);
CREATE INDEX ix_entity_project ON entity(project_id);

-- observation ----------------------------------------------------------------------
CREATE TABLE observation_v3 (
  id         INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  entity_id  INTEGER NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  ord        INTEGER NOT NULL,
  category   TEXT NOT NULL,
  content    TEXT NOT NULL,
  context    TEXT,
  tags       TEXT NOT NULL DEFAULT '[]',
  UNIQUE(entity_id, ord)
);
INSERT INTO observation_v3 (id, project_id, entity_id, ord, category, content, context, tags)
SELECT id, 1, entity_id, ord, category, content, context, tags FROM observation;
DROP TABLE observation;
ALTER TABLE observation_v3 RENAME TO observation;
CREATE INDEX ix_observation_entity ON observation(project_id, entity_id);

-- relation -------------------------------------------------------------------------
CREATE TABLE relation_v3 (
  id            INTEGER PRIMARY KEY,
  project_id    INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  from_id       INTEGER NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  to_id         INTEGER REFERENCES entity(id) ON DELETE SET NULL,
  to_name       TEXT NOT NULL,
  relation_type TEXT NOT NULL,
  context       TEXT,
  ord           INTEGER NOT NULL
);
INSERT INTO relation_v3 (id, project_id, from_id, to_id, to_name, relation_type, context, ord)
SELECT id, 1, from_id, to_id, to_name, relation_type, context, ord FROM relation;
DROP TABLE relation;
ALTER TABLE relation_v3 RENAME TO relation;
CREATE INDEX ix_relation_from       ON relation(from_id);
CREATE INDEX ix_relation_to         ON relation(to_id);
CREATE INDEX ix_relation_unresolved ON relation(project_id, to_name) WHERE to_id IS NULL;

-- change_log -----------------------------------------------------------------------
CREATE TABLE change_log_v3 (
  seq            INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id     INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  entity_id      INTEGER NOT NULL,
  operation      TEXT NOT NULL,
  file_path      TEXT NOT NULL,
  prev_file_path TEXT,
  checksum       TEXT,
  source         TEXT NOT NULL,
  at             TEXT NOT NULL
);
INSERT INTO change_log_v3 (seq, project_id, entity_id, operation, file_path, prev_file_path,
                           checksum, source, at)
SELECT seq, 1, entity_id, operation, file_path, prev_file_path, checksum, source, at
  FROM change_log;
DROP TABLE change_log;
ALTER TABLE change_log_v3 RENAME TO change_log;
CREATE INDEX ix_change_log_project ON change_log(project_id, seq);

-- search_row -----------------------------------------------------------------------
CREATE TABLE search_row_v3 (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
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
INSERT INTO search_row_v3 (id, project_id, row_type, ref_id, entity_id, permalink, title,
                           stems, snippet, metadata, created_at, updated_at)
SELECT id, 1, row_type, ref_id, entity_id, permalink, title, stems, snippet, metadata,
       created_at, updated_at FROM search_row;
DROP TABLE search_row;
ALTER TABLE search_row_v3 RENAME TO search_row;
CREATE INDEX ix_search_row_entity  ON search_row(entity_id);
CREATE INDEX ix_search_row_type    ON search_row(row_type);
CREATE INDEX ix_search_row_project ON search_row(project_id);

-- memory_time ----------------------------------------------------------------------
CREATE TABLE memory_time_v3 (
  id              INTEGER PRIMARY KEY,
  project_id      INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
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
INSERT INTO memory_time_v3 (id, project_id, source_type, source_id, entity_id, time_kind,
                            range_axis, lower_value, upper_value, lower_inclusive,
                            upper_inclusive, is_empty, source_text)
SELECT id, 1, source_type, source_id, entity_id, time_kind, range_axis, lower_value,
       upper_value, lower_inclusive, upper_inclusive, is_empty, source_text FROM memory_time;
DROP TABLE memory_time;
ALTER TABLE memory_time_v3 RENAME TO memory_time;
CREATE INDEX ix_time_source  ON memory_time(source_type, source_id);
CREATE INDEX ix_time_entity  ON memory_time(entity_id);
CREATE INDEX ix_time_project ON memory_time(project_id);

PRAGMA foreign_keys = ON;
"""

META_SQL = """
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""
