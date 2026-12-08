"""Upgrading an existing index.

A vault that was indexed before M2 has a version-1 database, and one from before M3 has a
version-2 database with no project dimension. Projections are rebuildable, so a migration is
allowed to throw them away and force a reindex -- what it must not do is leave a database
whose schema and contents disagree.

The old shapes come from ``frozen_schema`` rather than from ``memory.store.schema``: importing
today's DDL would build the new shape and then "upgrade" it, which tests nothing.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from frozen_schema import V1_CORE_SQL, V2_SEARCH_SQL

from memory.index.project import reindex_vault
from memory.store.db import connect
from memory.store.schema import META_SQL, SCHEMA_VERSION


def make_v1_index(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.executescript(META_SQL)
    connection.executescript(V1_CORE_SQL)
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


def make_v2_index(db_path: Path) -> None:
    """A version-2 index: complete, graph-bearing, and unaware of projects."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.executescript(META_SQL)
    connection.executescript(V1_CORE_SQL)
    connection.executescript(V2_SEARCH_SQL)
    connection.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '2')")
    connection.execute(
        """
        INSERT INTO entity
            (external_id, file_path, permalink, title, note_type, metadata,
             checksum, mtime, size, created_at, updated_at)
        VALUES ('ext-1', 'notes/a.md', 'a', 'A', 'note', '{}', 'stale', 1.0, 1,
                '2026-01-01T00:00:00.000000Z', '2026-01-01T00:00:00.000000Z')
        """
    )
    connection.execute(
        """
        INSERT INTO relation (from_id, to_id, to_name, relation_type, ord)
        VALUES (1, NULL, 'B', 'links_to', 0)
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


def test_a_version_two_index_gains_a_project_for_its_existing_rows(tmp_path: Path):
    db_path = tmp_path / ".memory" / "index.db"
    make_v2_index(db_path)

    connection = connect(db_path)
    try:
        # The migration runs from version 2 alone, so the project it creates stands for
        # the whole vault and every pre-existing row must point at it.
        projects = connection.execute("SELECT id, name, root_path FROM project").fetchall()
        assert [tuple(row) for row in projects] == [(1, "default", "")]

        entity = connection.execute(
            "SELECT project_id, file_path FROM entity"
        ).fetchone()
        assert tuple(entity) == (1, "notes/a.md")

        relation = connection.execute(
            "SELECT project_id, to_name, to_id FROM relation"
        ).fetchone()
        assert tuple(relation) == (1, "B", None)

        # The edge is still unresolved, which is the state forward-reference resolution
        # expects to find and reconnect.
        assert connection.execute(
            "SELECT COUNT(*) FROM relation WHERE to_id IS NULL"
        ).fetchone()[0] == 1
    finally:
        connection.close()


def test_a_migrated_vault_reindexes_into_the_project_that_owns_each_note(tmp_path: Path):
    db_path = tmp_path / ".memory" / "index.db"
    make_v2_index(db_path)

    notes = tmp_path / "notes"
    notes.mkdir()
    warmup = tmp_path / "warmup"
    warmup.mkdir()
    (notes / "a.md").write_text("---\ntitle: A\n---\n- [fact] in notes\n", encoding="utf-8")
    (warmup / "b-here.md").write_text("---\ntitle: B\n---\n- [fact] elsewhere\n", encoding="utf-8")

    connection = connect(db_path)
    try:
        reindex_vault(connection, tmp_path)
        rows = connection.execute(
            "SELECT e.file_path, p.name FROM entity e JOIN project p ON p.id = e.project_id "
            "ORDER BY e.file_path"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            ("notes/a.md", "notes"),
            ("warmup/b-here.md", "warmup"),
        ]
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
