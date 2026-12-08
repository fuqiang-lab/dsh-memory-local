"""Connection and schema management."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from memory.store.schema import (
    META_SQL,
    MIGRATION_1_TO_2_SQL,
    MIGRATION_2_TO_3_SQL,
    SCHEMA_SQL,
    SCHEMA_VERSION,
)

MEMORY_DIR = ".memory"
INDEX_FILENAME = "index.db"

# Applied in order from the stored version up to SCHEMA_VERSION.
MIGRATIONS: dict[int, str] = {1: MIGRATION_1_TO_2_SQL, 2: MIGRATION_2_TO_3_SQL}


def memory_dir(vault_root: Path) -> Path:
    return vault_root / MEMORY_DIR


def index_path(vault_root: Path) -> Path:
    return memory_dir(vault_root) / INDEX_FILENAME


def connect(db_path: Path) -> sqlite3.Connection:
    """Open (and if needed create) the index database."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode = WAL")
    # Required for the ON DELETE SET NULL that keeps an edge alive when its target is
    # deleted; SQLite enforces foreign keys only when this is on, per connection.
    connection.execute("PRAGMA foreign_keys = ON")
    ensure_schema(connection)
    return connection


def ensure_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(META_SQL)
    row = connection.execute(
        "SELECT value FROM meta WHERE key = 'schema_version'"
    ).fetchone()

    if row is None:
        connection.executescript(SCHEMA_SQL)
        _set_version(connection, SCHEMA_VERSION)
        connection.commit()
        return

    version = int(row["value"])
    if version == SCHEMA_VERSION:
        return
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"index schema is version {version}, newer than this build's "
            f"{SCHEMA_VERSION}; upgrade the tool or point it at a different vault"
        )

    for step in range(version, SCHEMA_VERSION):
        # A table rebuild must drop the old table while its children still reference it.
        # SQLite ignores a PRAGMA inside a transaction, so the guard belongs out here
        # rather than in the migration script text.
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.executescript(MIGRATIONS[step])
        connection.execute("PRAGMA foreign_keys = ON")
    _set_version(connection, SCHEMA_VERSION)
    # Projections are rebuildable, so a migration never has to preserve them. Clearing
    # the derived state and the stored checksums makes the next reindex fill them in,
    # rather than leaving rows that quietly disagree with the schema that made them.
    connection.execute("DELETE FROM search_fts")
    connection.execute("DELETE FROM search_row")
    connection.execute("DELETE FROM memory_time")
    connection.execute("UPDATE entity SET checksum = NULL")
    connection.commit()


def _set_version(connection: sqlite3.Connection, version: int) -> None:
    connection.execute(
        "INSERT INTO meta (key, value) VALUES ('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(version),),
    )
