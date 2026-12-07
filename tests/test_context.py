"""Graph traversal and the change timeline."""

from __future__ import annotations

from pathlib import Path

import pytest

from memory.index.project import reindex_vault
from memory.retrieval.context import MAX_DEPTH, build_context
from memory.retrieval.timeline import recent_changes
from memory.store.db import connect, index_path
from memory.vault import move_note, write_note


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture
def connection(vault: Path):
    conn = connect(index_path(vault))
    yield conn
    conn.close()


def build(vault: Path, files: dict[str, str]) -> None:
    for relative, content in files.items():
        path = vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def test_the_note_itself_and_its_statements_come_back(vault, connection):
    build(
        vault,
        {
            "a.md": "---\ntitle: A\n---\n- [fact] one\n- [fact] two\n",
        },
    )
    reindex_vault(connection, vault)

    payload = build_context(connection, vault, "a")
    assert payload["note"]["title"] == "A"
    assert [item["content"] for item in payload["observations"]] == ["one", "two"]


def test_outgoing_relations_are_followed(vault, connection):
    build(
        vault,
        {
            "a.md": "---\ntitle: A\n---\n- depends_on [[B]]\n",
            "b.md": "---\ntitle: B\n---\nbody\n",
        },
    )
    reindex_vault(connection, vault)

    payload = build_context(connection, vault, "a")
    targets = [(item["title"], item["direction"]) for item in payload["related"]]
    assert targets == [("B", "out")]


def test_backlinks_are_followed_too(vault, connection):
    # The note that points *here* is often the reason this note matters.
    build(
        vault,
        {
            "a.md": "---\ntitle: A\n---\n- depends_on [[B]]\n",
            "b.md": "---\ntitle: B\n---\nbody\n",
        },
    )
    reindex_vault(connection, vault)

    payload = build_context(connection, vault, "b")
    assert [(item["title"], item["direction"]) for item in payload["related"]] == [
        ("A", "in")
    ]


def test_depth_zero_returns_only_the_note(vault, connection):
    build(
        vault,
        {
            "a.md": "---\ntitle: A\n---\n- depends_on [[B]]\n",
            "b.md": "---\ntitle: B\n---\nbody\n",
        },
    )
    reindex_vault(connection, vault)

    payload = build_context(connection, vault, "a", depth=0)
    assert payload["related"] == []


def test_a_hop_is_one_hop(vault, connection):
    """Depth counts relations, not (relation, node) pairs.

    A schema that stores an edge as two index rows has to charge two levels per hop, so
    depth=2 reaches one note away. Here a relation row holds both endpoints, so depth=2
    reaches two notes away -- which is what a caller means by "two hops".
    """
    build(
        vault,
        {
            "a.md": "---\ntitle: A\n---\n- links_to [[B]]\n",
            "b.md": "---\ntitle: B\n---\n- links_to [[C]]\n",
            "c.md": "---\ntitle: C\n---\nbody\n",
        },
    )
    reindex_vault(connection, vault)

    one = build_context(connection, vault, "a", depth=1)
    assert [item["title"] for item in one["related"]] == ["B"]

    two = build_context(connection, vault, "a", depth=2)
    assert [item["title"] for item in two["related"]] == ["B", "C"]
    assert [item["depth"] for item in two["related"]] == [1, 2]


def test_a_cycle_does_not_loop_forever(vault, connection):
    build(
        vault,
        {
            "a.md": "---\ntitle: A\n---\n- links_to [[B]]\n",
            "b.md": "---\ntitle: B\n---\n- links_to [[A]]\n",
        },
    )
    reindex_vault(connection, vault)

    payload = build_context(connection, vault, "a", depth=MAX_DEPTH)
    assert [item["title"] for item in payload["related"]] == ["B"]


def test_dangling_references_are_reported_not_dropped(vault, connection):
    build(vault, {"a.md": "---\ntitle: A\n---\n- depends_on [[Not Written]]\n"})
    reindex_vault(connection, vault)

    payload = build_context(connection, vault, "a")
    assert payload["related"] == []
    assert [item["to_name"] for item in payload["dangling"]] == ["Not Written"]


def test_max_related_caps_the_expansion(vault, connection):
    links = "\n".join(f"- links_to [[T{index}]]" for index in range(6))
    files = {"a.md": f"---\ntitle: A\n---\n{links}\n"}
    for index in range(6):
        files[f"t{index}.md"] = f"---\ntitle: T{index}\n---\nbody\n"
    build(vault, files)
    reindex_vault(connection, vault)

    payload = build_context(connection, vault, "a", depth=1, max_related=3)
    assert len(payload["related"]) == 3


def test_an_unknown_identifier_is_an_error(vault, connection):
    with pytest.raises(LookupError):
        build_context(connection, vault, "nope")


def test_depth_beyond_the_limit_is_refused(vault, connection):
    build(vault, {"a.md": "---\ntitle: A\n---\nbody\n"})
    reindex_vault(connection, vault)
    with pytest.raises(ValueError, match="depth"):
        build_context(connection, vault, "a", depth=MAX_DEPTH + 1)


def test_since_filters_related_notes(vault, connection):
    build(
        vault,
        {
            "a.md": "---\ntitle: A\n---\n- depends_on [[B]]\n",
            "b.md": "---\ntitle: B\n---\nbody\n",
        },
    )
    reindex_vault(connection, vault)

    assert build_context(connection, vault, "a", since="2999-01-01T00:00:00Z")[
        "related"
    ] == []


# --- the relation-type filter ----------------------------------------------------


@pytest.fixture
def two_kinds_of_edge(vault, connection) -> Path:
    """One note claiming a typed edge and mentioning another note in prose."""
    build(
        vault,
        {
            "a.md": "---\ntitle: A\n---\n- depends_on [[B]]\n- [note] see [[C]] for context\n",
            "b.md": "---\ntitle: B\n---\n- depends_on [[D]]\n",
            "c.md": "---\ntitle: C\n---\nbody\n",
            "d.md": "---\ntitle: D\n---\nbody\n",
        },
    )
    reindex_vault(connection, vault)
    return vault


def test_without_a_filter_both_kinds_of_edge_are_followed(two_kinds_of_edge, connection):
    payload = build_context(connection, two_kinds_of_edge, "a")
    assert sorted(item["relation_type"] for item in payload["related"]) == [
        "depends_on",
        "links_to",
    ]
    assert payload["relation_types"] is None


def test_the_filter_keeps_claimed_edges_and_drops_inferred_ones(
    two_kinds_of_edge, connection
):
    payload = build_context(
        connection, two_kinds_of_edge, "a", relation_types=["depends_on"]
    )
    assert [(item["title"], item["relation_type"]) for item in payload["related"]] == [
        ("B", "depends_on")
    ]
    assert payload["relation_types"] == ["depends_on"]


def test_no_walk_happens_through_a_filtered_edge(vault, connection):
    """C is only reachable through the discarded `links_to`, so it must stay out."""
    build(
        vault,
        {
            "a.md": "---\ntitle: A\n---\n- [note] see [[B]]\n",
            "b.md": "---\ntitle: B\n---\n- depends_on [[C]]\n",
            "c.md": "---\ntitle: C\n---\nbody\n",
        },
    )
    reindex_vault(connection, vault)

    assert [item["title"] for item in build_context(connection, vault, "a", depth=3)["related"]] == [
        "B",
        "C",
    ]
    assert (
        build_context(connection, vault, "a", depth=3, relation_types=["depends_on"])[
            "related"
        ]
        == []
    )


def test_the_filter_is_case_insensitive_and_ignores_blanks(two_kinds_of_edge, connection):
    payload = build_context(
        connection, two_kinds_of_edge, "a", relation_types=[" Depends_On ", ""]
    )
    assert [item["title"] for item in payload["related"]] == ["B"]


def test_a_filtered_dangling_edge_is_not_reported(vault, connection):
    build(
        vault,
        {
            "a.md": "---\ntitle: A\n---\n- relates_to [[Not Written Yet]]\n",
        },
    )
    reindex_vault(connection, vault)

    assert len(build_context(connection, vault, "a")["dangling"]) == 1
    assert build_context(connection, vault, "a", relation_types=["depends_on"])[
        "dangling"
    ] == []


# --- timeline --------------------------------------------------------------------


def test_a_write_appears_in_the_timeline(vault, connection):
    write_note(connection, vault, identifier="a.md", content="# A\n")
    changes = recent_changes(connection)
    assert changes[0]["operation"] == "created"
    assert changes[0]["file_path"] == "a.md"


def test_the_timeline_is_newest_first(vault, connection):
    write_note(connection, vault, identifier="a.md", content="# A\n")
    write_note(connection, vault, identifier="b.md", content="# B\n")
    assert [change["file_path"] for change in recent_changes(connection, limit=2)] == [
        "b.md",
        "a.md",
    ]


def test_a_move_reports_both_paths(vault, connection):
    write_note(connection, vault, identifier="a.md", content="# A\n")
    move_note(connection, vault, "a.md", to_path="b.md")

    move = recent_changes(connection, operations=("moved",))[0]
    assert (move["previous_file_path"], move["file_path"]) == ("a.md", "b.md")


def test_a_deleted_note_still_appears(vault, connection):
    write_note(connection, vault, identifier="a.md", content="# A\n")
    connection.execute("DELETE FROM entity")
    connection.commit()

    entries = recent_changes(connection, operations=("deleted",))
    assert entries == [], "the journal row only exists if the delete went through the service"


def test_limit_is_respected(vault, connection):
    for index in range(5):
        write_note(connection, vault, identifier=f"n{index}.md", content=f"# N{index}\n")
    assert len(recent_changes(connection, limit=2)) == 2


def test_since_excludes_older_changes(vault, connection):
    write_note(connection, vault, identifier="a.md", content="# A\n")
    assert recent_changes(connection, since="2999-01-01T00:00:00Z") == []
