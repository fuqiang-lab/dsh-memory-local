"""Projection behaviour: idempotency, address stability, and edges that outlive targets."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from memory.index.project import (
    delete_entity,
    project_note,
    reindex_vault,
)
from memory.store.db import connect, index_path, memory_dir


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture
def connection(vault: Path):
    memory_dir(vault).mkdir(parents=True, exist_ok=True)
    conn = connect(index_path(vault))
    yield conn
    conn.close()


def write(vault: Path, relative: str, content: str) -> str:
    path = vault / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return relative


def test_projects_entity_observations_and_relations(vault, connection):
    relative = write(
        vault,
        "notes/cache-layer.md",
        "---\ntitle: Cache Layer\ntype: decision\n---\n"
        "- [decision] use Redis #infra\n"
        "- depends_on [[Cache Client]]\n",
    )
    result = project_note(connection, vault, relative)

    assert result.operation == "created"
    assert (result.observations, result.relations) == (1, 1)

    entity = connection.execute("SELECT * FROM entity").fetchone()
    assert entity["title"] == "Cache Layer"
    assert entity["note_type"] == "decision"
    assert entity["permalink"] == "cache-layer"


def test_second_projection_of_an_unchanged_file_is_a_no_op(vault, connection):
    relative = write(vault, "a.md", "- [fact] stable\n")
    first = project_note(connection, vault, relative)
    second = project_note(connection, vault, relative)
    assert second.operation == "unchanged"
    assert second.external_id == first.external_id
    assert connection.execute("SELECT COUNT(*) AS n FROM observation").fetchone()["n"] == 1
    assert connection.execute("SELECT COUNT(*) AS n FROM change_log").fetchone()["n"] == 1


def test_unchanged_note_still_reports_its_warnings_when_asked(vault, connection):
    """A problem the author cannot see again after the first run reads as fixed."""
    relative = write(vault, "a.md", "- [decision] @asserted:2026-08-01 use Redis\n")
    first = project_note(connection, vault, relative)
    assert len(first.warnings) == 1

    quiet = project_note(connection, vault, relative)
    assert quiet.operation == "unchanged"
    assert quiet.warnings == ()

    loud = project_note(connection, vault, relative, recheck_warnings=True)
    assert loud.operation == "unchanged"
    assert loud.warnings == first.warnings


def test_editing_a_file_replaces_stale_observations(vault, connection):
    relative = write(vault, "a.md", "- [fact] first\n- [fact] second\n")
    project_note(connection, vault, relative)

    write(vault, "a.md", "- [fact] only\n")
    project_note(connection, vault, relative)

    contents = [
        row["content"]
        for row in connection.execute("SELECT content FROM observation ORDER BY ord")
    ]
    assert contents == ["only"]


def test_retitled_note_keeps_its_derived_permalink(vault, connection):
    relative = write(vault, "a.md", "---\ntitle: First Name\n---\nBody.\n")
    created = project_note(connection, vault, relative)
    assert created.permalink == "first-name"

    write(vault, "a.md", "---\ntitle: Second Name\n---\nBody.\n")
    updated = project_note(connection, vault, relative)

    assert updated.external_id == created.external_id
    assert updated.permalink == "first-name"

    entity = connection.execute("SELECT title, permalink FROM entity").fetchone()
    assert (entity["title"], entity["permalink"]) == ("Second Name", "first-name")


def test_explicit_frontmatter_permalink_replaces_a_derived_one(vault, connection):
    relative = write(vault, "a.md", "---\ntitle: A\n---\nBody.\n")
    assert project_note(connection, vault, relative).permalink == "a"

    write(vault, "a.md", "---\ntitle: A\npermalink: chosen-address\n---\nBody.\n")
    assert project_note(connection, vault, relative).permalink == "chosen-address"


def test_same_title_in_two_folders_keeps_distinct_permalinks(vault, connection):
    left = write(vault, "left/notes.md", "---\ntitle: Notes\n---\nBody.\n")
    right = write(vault, "right/notes.md", "---\ntitle: Notes\n---\nBody.\n")

    first = project_note(connection, vault, left)
    second = project_note(connection, vault, right)

    assert first.permalink != second.permalink
    assert second.permalink == "right-notes"


def test_deleting_a_target_leaves_the_edge_unresolved_not_dropped(vault, connection):
    source = write(vault, "a.md", "- depends_on [[Cache Client]]\n")
    target = write(vault, "b.md", "---\ntitle: Cache Client\n---\nBody.\n")
    project_note(connection, vault, source)
    project_note(connection, vault, target)

    resolved = connection.execute("SELECT to_id FROM relation").fetchone()
    assert resolved["to_id"] is not None

    write(vault, "b.md", "")  # keep the path out of the way, then drop it from the index
    assert delete_entity(connection, target) is True

    edge = connection.execute(
        "SELECT to_id, to_name FROM relation WHERE to_name = 'Cache Client'"
    ).fetchone()
    assert edge is not None, "the edge must survive its target"
    assert edge["to_id"] is None
    assert edge["to_name"] == "Cache Client"


def test_recreating_the_target_reconnects_the_edge(vault, connection):
    source = write(vault, "a.md", "- depends_on [[Cache Client]]\n")
    target = write(vault, "b.md", "---\ntitle: Cache Client\n---\nBody.\n")
    project_note(connection, vault, source)
    project_note(connection, vault, target)
    delete_entity(connection, target)

    write(vault, "b.md", "---\ntitle: Cache Client\n---\nBody.\n")
    project_note(connection, vault, target)

    edge = connection.execute(
        "SELECT to_id FROM relation WHERE to_name = 'Cache Client'"
    ).fetchone()
    assert edge["to_id"] is not None


def test_reindex_prunes_rows_for_deleted_files(vault, connection):
    write(vault, "a.md", "- [fact] keep me\n")
    write(vault, "b.md", "- [fact] delete me\n")
    reindex_vault(connection, vault)

    (vault / "b.md").unlink()
    result = reindex_vault(connection, vault)

    assert result.pruned == 1
    assert connection.execute("SELECT COUNT(*) AS n FROM entity").fetchone()["n"] == 1


def test_reindex_is_idempotent(vault, connection):
    write(vault, "a.md", "- [fact] one\n- links_to [[b]]\n")
    write(vault, "b.md", "- [fact] two\n")

    first = reindex_vault(connection, vault)
    snapshot = [
        tuple(row)
        for row in connection.execute("SELECT * FROM observation ORDER BY id").fetchall()
    ]
    second = reindex_vault(connection, vault)
    again = [
        tuple(row)
        for row in connection.execute("SELECT * FROM observation ORDER BY id").fetchall()
    ]

    assert (first.created, second.created) == (2, 0)
    assert second.unchanged == 2
    assert snapshot == again


def test_created_at_is_stable_across_reprojection(vault, connection):
    relative = write(vault, "a.md", "Body without canonical timestamps.\n")
    first = project_note(connection, vault, relative)
    stored = connection.execute("SELECT created_at FROM entity WHERE id = ?", (
        first.entity_id,
    )).fetchone()["created_at"]

    write(vault, "a.md", "Body edited.\n")
    project_note(connection, vault, relative)

    after = connection.execute(
        "SELECT created_at FROM entity WHERE id = ?", (first.entity_id,)
    ).fetchone()["created_at"]
    assert after == stored, "a content edit must not rewrite when the note began"


def test_foreign_keys_are_enforced(connection):
    enabled = connection.execute("PRAGMA foreign_keys").fetchone()[0]
    assert enabled == 1
