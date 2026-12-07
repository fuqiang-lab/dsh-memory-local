"""Upgrading an existing index.

A vault that was indexed before M2 has a version-1 database. Projections are rebuildable,
so the migration is allowed to throw them away and force a reindex -- what it must not do
is leave a database whose schema and contents disagree.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from memory.index.project import reindex_vault
from memory.store.db import connect
from memory.store.schema import CORE_SQL, META_SQL, SCHEMA_VERSION


def make_v1_index(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.executescript(META_SQL)
    connection.executescript(CORE_SQL)
    connection.execute(
        "INSERT INTO meta (key, value) VALUES ('schema_version', '1')"
    )
    connection.execute(
        """
        INSERT INTO entity
            (external_id, file_path, permalink, title, note_type, metadata,
             checksum, mtime, size, created_at, updated_at)
        VALUES ('ext-1', 'a.md', 'a', 'A', 'note', '{}', 'stale', 1.0, 1,
                '2026-01-01T00:00:00.000000Z', '2026-01-01T00:00:00.000000Z')
        """
    )
    connection.commit()
    connection.close()


def test_a_version_one_index_is_migrated_and_reprojected(tmp_path: Path):
    db_path = tmp_path / ".memory" / "index.db"
    make_v1_index(db_path)

    (tmp_path / "a.md").write_text(
        "---\ntitle: A\n---\n- [fact] @effective[2026-01-01,) migrated\n",
        encoding="utf-8",
    )

    connection = connect(db_path)
    try:
        version = connection.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()[0]
        assert int(version) == SCHEMA_VERSION

        # The stale projection state must be gone rather than half-filled.
        assert connection.execute("SELECT checksum FROM entity").fetchone()[0] is None
        assert connection.execute("SELECT COUNT(*) FROM search_row").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM memory_time").fetchone()[0] == 0

        result = reindex_vault(connection, tmp_path)
        assert result.updated == 1
        assert result.temporal_rows == 1
        assert connection.execute("SELECT COUNT(*) FROM search_row").fetchone()[0] == 2
    finally:
        connection.close()


def test_a_newer_index_is_refused_rather_than_downgraded(tmp_path: Path):
    db_path = tmp_path / ".memory" / "index.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.executescript(META_SQL)
    connection.execute(
        "INSERT INTO meta (key, value) VALUES ('schema_version', '99')"
    )
    connection.commit()
    connection.close()

    try:
        connect(db_path)
    except RuntimeError as error:
        assert "newer than this build" in str(error)
    else:
        raise AssertionError("a future schema must not be silently accepted")
