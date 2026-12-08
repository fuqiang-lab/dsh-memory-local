"""One project's subgraph: its notes and the edges between them.

`build_context` answers "what is near this note". This answers a different question --
"what does this project look like" -- so it takes a project instead of a starting note.
The closure rule is the same one the rest of the graph keeps: nodes and edges both belong
to the named project, and an edge into another project is reported as dangling rather than
followed.

Edges are reported once, as the relation row that holds them, not mirrored into an
incoming copy. A caller that wants both directions groups by `to_id` itself; duplicating
each edge would make `len(edges)` mean "twice the real count" for anyone counting them.
"""

from __future__ import annotations

from pathlib import Path

from memory.index.project import reindex_vault
from memory.retrieval.context import project_subgraph
from memory.store.db import connect


def note(tmp_path: Path, relative: str, body: str) -> None:
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def build(tmp_path: Path):
    connection = connect(tmp_path / ".memory" / "index.db")
    reindex_vault(connection, tmp_path)
    return connection


def two_projects(tmp_path: Path) -> None:
    note(
        tmp_path,
        "alpha/a1.md",
        "---\ntitle: A1\n---\n- depends_on [[A2]]\n- [[A3]] and [[B1]]\n",
    )
    note(tmp_path, "alpha/a2.md", "---\ntitle: A2\n---\n- blocks [[A1]]\n")
    note(tmp_path, "alpha/a3.md", "---\ntitle: A3\n---\n- [fact] a3\n")
    note(tmp_path, "beta/b1.md", "---\ntitle: B1\n---\n- [fact] b1\n")


def test_a_project_subgraph_holds_only_that_project_s_notes(tmp_path: Path):
    two_projects(tmp_path)
    connection = build(tmp_path)
    try:
        subgraph = project_subgraph(connection, "alpha")
        assert sorted(node["file_path"] for node in subgraph["nodes"]) == [
            "alpha/a1.md",
            "alpha/a2.md",
            "alpha/a3.md",
        ]
        assert "beta/b1.md" not in {node["file_path"] for node in subgraph["nodes"]}
    finally:
        connection.close()


def test_edges_inside_the_project_are_reported_resolved(tmp_path: Path):
    two_projects(tmp_path)
    connection = build(tmp_path)
    try:
        subgraph = project_subgraph(connection, "alpha")
        resolved = {
            (edge["from_path"], edge["relation_type"], edge["to_path"])
            for edge in subgraph["edges"]
        }
        assert resolved == {
            ("alpha/a1.md", "depends_on", "alpha/a2.md"),
            ("alpha/a1.md", "links_to", "alpha/a3.md"),
            ("alpha/a2.md", "blocks", "alpha/a1.md"),
        }
    finally:
        connection.close()


def test_an_edge_into_another_project_is_reported_as_dangling(tmp_path: Path):
    two_projects(tmp_path)
    connection = build(tmp_path)
    try:
        subgraph = project_subgraph(connection, "alpha")
        assert [
            (item["from_path"], item["to_name"]) for item in subgraph["dangling"]
        ] == [("alpha/a1.md", "B1")]
        # It is not an edge: nothing in this project has an id to point it at.
        assert all(edge["to_path"] is not None for edge in subgraph["edges"])
    finally:
        connection.close()


def test_a_project_with_no_notes_is_empty_rather_than_missing(tmp_path: Path):
    two_projects(tmp_path)
    connection = build(tmp_path)
    try:
        subgraph = project_subgraph(connection, "docker")
        assert subgraph["nodes"] == []
        assert subgraph["edges"] == []
        assert subgraph["dangling"] == []
        assert subgraph["project"]["name"] == "docker"
        assert subgraph["project"]["id"] is None
    finally:
        connection.close()


def test_the_known_counts_let_a_caller_see_a_truncated_graph(tmp_path: Path):
    two_projects(tmp_path)
    connection = build(tmp_path)
    try:
        subgraph = project_subgraph(connection, "alpha", limit=2)
        assert len(subgraph["nodes"]) == 2
        # The counts describe the project, not the page, so a truncated result is
        # distinguishable from a small project.
        assert subgraph["total_nodes"] == 3
        assert subgraph["total_edges"] == 3
    finally:
        connection.close()


def test_a_subgraph_can_omit_isolated_notes(tmp_path: Path):
    note(tmp_path, "alpha/lonely.md", "---\ntitle: Lonely\n---\n- [fact] nothing links here\n")
    note(tmp_path, "alpha/a.md", "---\ntitle: A\n---\n- depends_on [[B]]\n")
    note(tmp_path, "alpha/b.md", "---\ntitle: B\n---\n- [fact] b\n")

    connection = build(tmp_path)
    try:
        everything = project_subgraph(connection, "alpha")
        assert len(everything["nodes"]) == 3

        connected = project_subgraph(connection, "alpha", connected_only=True)
        assert sorted(node["file_path"] for node in connected["nodes"]) == [
            "alpha/a.md",
            "alpha/b.md",
        ]
    finally:
        connection.close()


def test_the_subgraph_reports_which_project_it_describes(tmp_path: Path):
    two_projects(tmp_path)
    connection = build(tmp_path)
    try:
        subgraph = project_subgraph(connection, "alpha")
        assert subgraph["project"]["name"] == "alpha"
        assert subgraph["project"]["root_path"] == "alpha"
        assert subgraph["project"]["id"] is not None
    finally:
        connection.close()


def test_a_merged_project_spans_the_directories_it_owns(tmp_path: Path):
    memory_dir = tmp_path / ".memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    (memory_dir / "config.toml").write_text(
        '[projects]\n"" = ["notes", "sessions"]\n', encoding="utf-8"
    )
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\n- captured_in [[Session One]]\n")
    note(tmp_path, "sessions/s1.md", "---\ntitle: Session One\n---\n- [note] checkpoint\n")
    note(tmp_path, "work/w.md", "---\ntitle: W\n---\n- [fact] w\n")

    connection = build(tmp_path)
    try:
        subgraph = project_subgraph(connection, "")
        assert sorted(node["file_path"] for node in subgraph["nodes"]) == [
            "notes/a.md",
            "sessions/s1.md",
        ]
        # The edge crosses two directories but stays inside one project, so it resolves.
        assert [
            (edge["from_path"], edge["to_path"]) for edge in subgraph["edges"]
        ] == [("notes/a.md", "sessions/s1.md")]
    finally:
        connection.close()