"""The graph closes inside one project.

Basic-memory gives every entity, observation, relation, and search record exactly one
project, and an edge may only connect two notes of the same project. This vault keeps that
rule, with projects chosen by how a note is filed rather than by configuration: the first
path segment is the project, and ``.memory/config.toml`` may merge directories that belong
together.

These tests pin the rule at the three places it can leak -- resolution, traversal, and
search -- because a leak in any one of them reports knowledge the caller cannot read.
"""

from __future__ import annotations

from pathlib import Path

from memory.index.project import reindex_vault
from memory.retrieval.context import build_context
from memory.retrieval.query import SearchQuery
from memory.retrieval.search import search
from memory.store.db import connect
from memory.store.projects import ROOT_PROJECT, load_layout, project_for_path


def note(tmp_path: Path, relative: str, body: str) -> None:
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def open_vault(tmp_path: Path):
    connection = connect(tmp_path / ".memory" / "index.db")
    reindex_vault(connection, tmp_path)
    return connection


def project_ids(connection) -> dict[str, int]:
    rows = connection.execute("SELECT name, id FROM project").fetchall()
    return {row["name"]: int(row["id"]) for row in rows}


def test_each_top_level_directory_is_its_own_project(tmp_path: Path):
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\n- [fact] in notes\n")
    note(tmp_path, "work/b.md", "---\ntitle: B\n---\n- [fact] in work\n")
    note(tmp_path, "loose.md", "---\ntitle: Loose\n---\n- [fact] at the root\n")

    connection = open_vault(tmp_path)
    try:
        rows = connection.execute(
            "SELECT e.file_path, p.name FROM entity e JOIN project p ON p.id = e.project_id "
            "ORDER BY e.file_path"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            ("loose.md", ROOT_PROJECT),
            ("notes/a.md", "notes"),
            ("work/b.md", "work"),
        ]
    finally:
        connection.close()


def test_a_link_resolves_only_inside_the_carrying_note_s_project(tmp_path: Path):
    # Two projects each own a note called "Shared". A vault-wide index could not tell them
    # apart and would leave both references dangling; a per-project index resolves each to
    # its own project's note.
    note(tmp_path, "notes/shared.md", "---\ntitle: Shared\n---\n- [fact] notes copy\n")
    note(tmp_path, "work/shared.md", "---\ntitle: Shared\n---\n- [fact] work copy\n")
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\n- depends_on [[Shared]]\n")
    note(tmp_path, "work/b.md", "---\ntitle: B\n---\n- depends_on [[Shared]]\n")

    connection = open_vault(tmp_path)
    try:
        rows = connection.execute(
            """
            SELECT src.file_path AS src, dst.file_path AS dst
              FROM relation r
              JOIN entity src ON src.id = r.from_id
              JOIN entity dst ON dst.id = r.to_id
             ORDER BY src.file_path
            """
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            ("notes/a.md", "notes/shared.md"),
            ("work/b.md", "work/shared.md"),
        ]
    finally:
        connection.close()


def test_a_link_never_crosses_into_another_project(tmp_path: Path):
    # "Elsewhere" exists, but not in the source note's project. The edge must stay
    # unresolved rather than reach across the boundary.
    note(tmp_path, "work/elsewhere.md", "---\ntitle: Elsewhere\n---\n- [fact] other\n")
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\n- depends_on [[Elsewhere]]\n")

    connection = open_vault(tmp_path)
    try:
        row = connection.execute(
            "SELECT r.to_id, r.to_name, p.name AS project FROM relation r "
            "JOIN project p ON p.id = r.project_id"
        ).fetchone()
        assert row["to_id"] is None
        assert row["to_name"] == "Elsewhere"
        assert row["project"] == "notes"
    finally:
        connection.close()


def test_walking_the_graph_stops_at_the_project_boundary(tmp_path: Path):
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\n- depends_on [[B]]\n")
    note(tmp_path, "notes/b.md", "---\ntitle: B\n---\n- depends_on [[C]]\n")
    note(tmp_path, "work/c.md", "---\ntitle: C\n---\n- [fact] in another project\n")

    connection = open_vault(tmp_path)
    try:
        # B is reachable from A; C is not, because C lives in `work`. B's edge to C is
        # unresolved for exactly that reason, so it shows up as a dangling reference.
        result = build_context(connection, tmp_path, "a", depth=2)
        assert [item["title"] for item in result["related"]] == ["B"]
        assert [item["to_name"] for item in result["dangling"]] == ["C"]
    finally:
        connection.close()


def test_search_can_be_limited_to_one_project(tmp_path: Path):
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\n- [fact] cache layer\n")
    note(tmp_path, "work/b.md", "---\ntitle: B\n---\n- [fact] cache layer\n")

    connection = open_vault(tmp_path)
    try:
        ids = project_ids(connection)
        everything = search(connection, SearchQuery(text="cache", limit=10))
        assert {hit.file_path for hit in everything} == {"notes/a.md", "work/b.md"}

        scoped = search(
            connection,
            SearchQuery(text="cache", limit=10, project_ids=(ids["notes"],)),
        )
        assert {hit.file_path for hit in scoped} == {"notes/a.md"}

        # An explicitly empty scope is "no projects", not "all projects".
        assert search(connection, SearchQuery(text="cache", limit=10, project_ids=())) == []
    finally:
        connection.close()


def test_a_configured_project_merges_the_directories_it_names(tmp_path: Path):
    memory = tmp_path / ".memory"
    memory.mkdir(parents=True, exist_ok=True)
    (memory / "config.toml").write_text(
        '[projects]\nnotes = ["notes", "sessions", "captures"]\n', encoding="utf-8"
    )

    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\n- [fact] a\n")
    note(tmp_path, "sessions/s1.md", "---\ntitle: S1\n---\n- [fact] s\n")
    note(tmp_path, "captures/remember-1.md", "---\ntitle: R\n---\n- [fact] r\n")
    note(tmp_path, "work/w.md", "---\ntitle: W\n---\n- [fact] w\n")

    connection = open_vault(tmp_path)
    try:
        rows = connection.execute(
            "SELECT e.file_path, p.name FROM entity e JOIN project p ON p.id = e.project_id "
            "ORDER BY e.file_path"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            ("captures/remember-1.md", "notes"),
            ("notes/a.md", "notes"),
            ("sessions/s1.md", "notes"),
            ("work/w.md", "work"),
        ]
    finally:
        connection.close()


def test_a_merged_project_resolves_links_across_its_directories(tmp_path: Path):
    memory = tmp_path / ".memory"
    memory.mkdir(parents=True, exist_ok=True)
    (memory / "config.toml").write_text(
        '[projects]\nnotes = ["notes", "sessions"]\n', encoding="utf-8"
    )

    note(tmp_path, "sessions/s1.md", "---\ntitle: Session One\n---\n- [fact] checkpoint\n")
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\n- captured_in [[Session One]]\n")

    connection = open_vault(tmp_path)
    try:
        row = connection.execute(
            "SELECT dst.file_path AS dst FROM relation r "
            "JOIN entity dst ON dst.id = r.to_id"
        ).fetchone()
        assert row["dst"] == "sessions/s1.md"
    finally:
        connection.close()


def test_a_stale_config_entry_cannot_invent_a_project(tmp_path: Path):
    # `gone` is configured but holds no notes. It must not create an empty project, and
    # it must not swallow the directories that do exist.
    memory = tmp_path / ".memory"
    memory.mkdir(parents=True, exist_ok=True)
    (memory / "config.toml").write_text(
        '[projects]\nnotes = ["gone", "notes"]\n', encoding="utf-8"
    )
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\n- [fact] a\n")

    connection = open_vault(tmp_path)
    try:
        assert list(project_ids(connection)) == ["notes"]
    finally:
        connection.close()


def test_a_corrupt_config_falls_back_to_the_default_layout(tmp_path: Path):
    memory = tmp_path / ".memory"
    memory.mkdir(parents=True, exist_ok=True)
    (memory / "config.toml").write_text("this is not toml {{{", encoding="utf-8")
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\n- [fact] a\n")

    layout = load_layout(tmp_path, directories=["notes"])
    assert layout.project_for("notes/a.md") == "notes"

    connection = open_vault(tmp_path)
    try:
        assert list(project_ids(connection)) == ["notes"]
    finally:
        connection.close()


def test_project_resolution_is_decided_by_path_not_content(tmp_path: Path):
    layout = load_layout(tmp_path, directories=["notes", "work"])
    assert layout.project_for("notes/a.md") == "notes"
    assert layout.project_for("work/deep/b.md") == "work"
    assert layout.project_for("loose.md") == ROOT_PROJECT
    # Windows separators and leading slashes are the same path.
    assert layout.project_for("/notes\\a.md") == "notes"


def test_project_for_path_creates_the_project_on_demand(tmp_path: Path):
    connection = connect(tmp_path / ".memory" / "index.db")
    try:
        layout = load_layout(tmp_path, directories=["notes"])
        first = project_for_path(
            connection, "notes/a.md", layout, created_at="2026-01-01T00:00:00.000000Z"
        )
        second = project_for_path(
            connection, "notes/b.md", layout, created_at="2026-01-01T00:00:00.000000Z"
        )
        assert first == second
        assert connection.execute("SELECT COUNT(*) FROM project").fetchone()[0] == 1
    finally:
        connection.close()