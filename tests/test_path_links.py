"""Path-shaped link targets, and the graph's rule for them.

A Markdown link names a file, so the graph stores the path the author wrote and resolves it
against the note's own location. That resolution is what makes a path link worth writing:
it is the only spelling that can name one of two same-titled notes without ambiguity.

Two failure modes are pinned here. A path that names no file stays unresolved -- the same
state as a link to a note not yet written -- rather than silently binding to a title or a
slug that happens to look like it. And a path that climbs above the vault names nothing in
this vault, so it is never an edge into it.
"""

from __future__ import annotations

from pathlib import Path

from memory.index.project import reindex_vault
from memory.index.resolve import is_path_target, resolve_path_target
from memory.store.db import connect


def note(tmp_path: Path, relative: str, body: str) -> None:
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def build(tmp_path: Path):
    connection = connect(tmp_path / ".memory" / "index.db")
    reindex_vault(connection, tmp_path)
    return connection


def edges_from(connection, source: str) -> list[tuple[str, str | None]]:
    rows = connection.execute(
        """
        SELECT r.to_name AS to_name, dst.file_path AS to_path
          FROM relation r
          JOIN entity src ON src.id = r.from_id
          LEFT JOIN entity dst ON dst.id = r.to_id
         WHERE src.file_path = ?
         ORDER BY r.to_name
        """,
        (source,),
    ).fetchall()
    return [(row["to_name"], row["to_path"]) for row in rows]


# --- Which spellings are paths ---------------------------------------------------


def test_path_spellings_are_recognized():
    assert is_path_target("guide.md")
    assert is_path_target("./same.md")
    assert is_path_target("../guides/note.md")
    assert is_path_target("/notes/a.md")
    assert is_path_target("dir/note")


def test_a_bare_title_is_not_a_path():
    # Adding `.md` to every title would invent a file path nobody wrote.
    assert not is_path_target("Getting Started")
    assert not is_path_target("cache-layer")
    assert not is_path_target("")


# --- Resolving a path against the note that carries it ---------------------------


def test_a_relative_path_resolves_against_the_source_directory():
    assert resolve_path_target("notes/deep/a.md", "b.md") == "notes/deep/b.md"
    assert resolve_path_target("notes/deep/a.md", "../b.md") == "notes/b.md"
    assert resolve_path_target("notes/deep/a.md", "./b.md") == "notes/deep/b.md"


def test_a_leading_slash_addresses_the_vault_root():
    assert resolve_path_target("notes/deep/a.md", "/notes/b.md") == "notes/b.md"


def test_a_path_climbing_above_the_root_names_nothing():
    assert resolve_path_target("a.md", "../b.md") is None
    assert resolve_path_target("notes/a.md", "../../b.md") is None


# --- The graph -------------------------------------------------------------------


def test_a_relative_markdown_link_resolves_to_its_file(tmp_path: Path):
    note(tmp_path, "notes/guide.md", "---\ntitle: Guide\n---\n- [fact] g\n")
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\nSee [the guide](guide.md).\n")

    connection = build(tmp_path)
    try:
        assert edges_from(connection, "notes/a.md") == [("guide.md", "notes/guide.md")]
    finally:
        connection.close()


def test_a_dot_relative_link_reaches_a_nested_directory(tmp_path: Path):
    note(tmp_path, "notes/deep/same.md", "---\ntitle: Same\n---\n- [fact] s\n")
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\nSee [s](./deep/same.md).\n")

    connection = build(tmp_path)
    try:
        assert edges_from(connection, "notes/a.md") == [
            ("./deep/same.md", "notes/deep/same.md")
        ]
    finally:
        connection.close()


def test_a_path_picks_between_two_notes_with_the_same_title(tmp_path: Path):
    # This is the whole reason to write a path link: `[[Shared]]` cannot tell these two
    # apart, but `notes/one/shared.md` can.
    note(tmp_path, "notes/one/shared.md", "---\ntitle: Shared\n---\n- [fact] one\n")
    note(tmp_path, "notes/two/shared.md", "---\ntitle: Shared\n---\n- [fact] two\n")
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\nSee [s](./one/shared.md).\n")

    connection = build(tmp_path)
    try:
        assert edges_from(connection, "notes/a.md") == [
            ("./one/shared.md", "notes/one/shared.md")
        ]
    finally:
        connection.close()


def test_a_path_to_a_missing_file_stays_unresolved(tmp_path: Path):
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\nSee [x](./not-yet.md).\n")

    connection = build(tmp_path)
    try:
        assert edges_from(connection, "notes/a.md") == [("./not-yet.md", None)]
    finally:
        connection.close()


def test_a_path_never_binds_to_a_title_that_looks_like_it(tmp_path: Path):
    # A note titled "guide.md" is not the file `guide.md`. The two namespaces stay apart.
    note(tmp_path, "notes/decoy.md", "---\ntitle: guide.md\n---\n- [fact] decoy\n")
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\nSee [g](./absent.md).\n")

    connection = build(tmp_path)
    try:
        assert edges_from(connection, "notes/a.md") == [("./absent.md", None)]
    finally:
        connection.close()


def test_a_path_that_escapes_the_vault_is_not_an_edge(tmp_path: Path):
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\nSee [out](../../outside.md).\n")

    connection = build(tmp_path)
    try:
        # The edge is still recorded -- the author wrote it -- but it names nothing this
        # vault owns, so it stays unresolved rather than pointing outside.
        assert edges_from(connection, "notes/a.md") == [("../../outside.md", None)]
    finally:
        connection.close()


def test_a_path_link_resolves_once_its_target_appears(tmp_path: Path):
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\nSee [x](./later.md).\n")

    connection = build(tmp_path)
    try:
        assert edges_from(connection, "notes/a.md") == [("./later.md", None)]
        note(tmp_path, "notes/later.md", "---\ntitle: Later\n---\n- [fact] arrived\n")
        reindex_vault(connection, tmp_path)
        assert edges_from(connection, "notes/a.md") == [("./later.md", "notes/later.md")]
    finally:
        connection.close()


def test_a_wikilink_written_as_a_path_follows_the_same_rule(tmp_path: Path):
    note(tmp_path, "notes/guide.md", "---\ntitle: Guide\n---\n- [fact] g\n")
    note(tmp_path, "notes/a.md", "---\ntitle: A\n---\nSee [[./guide.md]].\n")

    connection = build(tmp_path)
    try:
        assert edges_from(connection, "notes/a.md") == [("./guide.md", "notes/guide.md")]
    finally:
        connection.close()