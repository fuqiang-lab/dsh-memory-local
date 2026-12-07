"""Write path: atomicity, the revision guard, and identity that survives a move."""

from __future__ import annotations

from pathlib import Path

import pytest

from memory.retrieval.query import SearchQuery
from memory.retrieval.search import search
from memory.store.db import connect, index_path
from memory.vault import (
    AmbiguousNote,
    ChecksumConflict,
    NoteContentError,
    NoteError,
    NoteExists,
    NoteNotFound,
    delete_note,
    edit_note,
    file_checksum,
    move_note,
    write_note,
)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture
def connection(vault: Path):
    conn = connect(index_path(vault))
    yield conn
    conn.close()


def test_write_creates_the_file_and_its_index_rows(vault, connection):
    result = write_note(
        connection,
        vault,
        identifier="notes/cache-layer.md",
        content="---\ntitle: Cache Layer\ntype: decision\n---\n"
        "- [decision] @effective[2026-07-27,) 使用 Memcached\n",
    )

    assert result.operation == "created"
    assert (vault / "notes/cache-layer.md").exists()

    entity = connection.execute("SELECT * FROM entity").fetchone()
    assert entity["title"] == "Cache Layer"
    assert entity["note_type"] == "decision"
    assert connection.execute("SELECT COUNT(*) FROM observation").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM memory_time").fetchone()[0] == 1


def test_the_written_file_carries_its_permalink(vault, connection):
    write_note(connection, vault, identifier="a.md", content="# A\n")
    text = (vault / "a.md").read_text(encoding="utf-8")
    assert "permalink: a" in text, "the address must live in the file, not only the index"


def test_index_matches_the_bytes_that_landed_on_disk(vault, connection):
    write_note(
        connection,
        vault,
        identifier="a.md",
        content="# A\n\n- [fact] indexed content\n",
    )
    on_disk = (vault / "a.md").read_bytes()
    stored = connection.execute("SELECT checksum FROM entity").fetchone()[0]
    assert stored == file_checksum(vault / "a.md")

    # And the projection reflects the file, not the request.
    hits = search(connection, SearchQuery(text="indexed content"))
    assert hits and hits[0].file_path == "a.md"
    assert on_disk.decode("utf-8").endswith("\n")


def test_writing_over_an_existing_note_requires_overwrite(vault, connection):
    write_note(connection, vault, identifier="a.md", content="# A\n\noriginal\n")
    with pytest.raises(NoteExists):
        write_note(connection, vault, identifier="a.md", content="# A\n\nreplacement\n")
    assert "original" in (vault / "a.md").read_text(encoding="utf-8")


def test_a_matching_checksum_allows_the_replacement(vault, connection):
    first = write_note(connection, vault, identifier="a.md", content="# A\n\noriginal\n")
    second = write_note(
        connection,
        vault,
        identifier="a.md",
        content="# A\n\nreplacement\n",
        expected_checksum=first.checksum,
    )
    assert second.operation == "updated"
    assert "replacement" in (vault / "a.md").read_text(encoding="utf-8")


def test_a_stale_checksum_is_a_conflict_not_a_missing_note(vault, connection):
    first = write_note(connection, vault, identifier="a.md", content="# A\n\none\n")
    write_note(
        connection,
        vault,
        identifier="a.md",
        content="# A\n\ntwo\n",
        expected_checksum=first.checksum,
    )

    with pytest.raises(ChecksumConflict) as caught:
        write_note(
            connection,
            vault,
            identifier="a.md",
            content="# A\n\nthree\n",
            expected_checksum=first.checksum,
        )
    assert caught.value.actual != caught.value.expected


def test_a_checksum_against_a_deleted_note_is_missing_not_a_conflict(vault, connection):
    first = write_note(connection, vault, identifier="a.md", content="# A\n")
    delete_note(connection, vault, "a.md")

    with pytest.raises(NoteNotFound):
        write_note(
            connection,
            vault,
            identifier="a.md",
            content="# A\n",
            expected_checksum=first.checksum,
        )


def test_overwrite_keeps_frontmatter_keys_the_new_content_does_not_set(vault, connection):
    write_note(
        connection,
        vault,
        identifier="a.md",
        content="---\ntitle: A\nstatus: active\n---\nold body\n",
    )
    write_note(
        connection,
        vault,
        identifier="a.md",
        content="---\ntitle: A\n---\nnew body\n",
        overwrite=True,
    )

    text = (vault / "a.md").read_text(encoding="utf-8")
    assert "status: active" in text, "a body rewrite must not drop an existing key"
    assert "new body" in text
    assert "old body" not in text


def test_explicit_arguments_win_over_kept_frontmatter(vault, connection):
    write_note(
        connection,
        vault,
        identifier="a.md",
        content="---\ntitle: A\nstatus: active\n---\nbody\n",
    )
    write_note(
        connection,
        vault,
        identifier="a.md",
        content="---\ntitle: A\n---\nbody\n",
        metadata={"status": "archived"},
        overwrite=True,
    )
    assert "status: archived" in (vault / "a.md").read_text(encoding="utf-8")


def test_a_note_can_be_addressed_by_title_and_directory(vault, connection):
    result = write_note(
        connection, vault, title="Cache Layer", directory="notes", content="# Body\n"
    )
    assert result.file_path == "notes/cache-layer.md"


def test_a_stray_temp_file_is_not_left_behind(vault, connection):
    write_note(connection, vault, identifier="a.md", content="# A\n")
    leftovers = [path.name for path in (vault).iterdir() if path.name.endswith(".tmp")]
    assert leftovers == []


def test_edit_replaces_one_section_and_leaves_the_rest(vault, connection):
    write_note(
        connection,
        vault,
        identifier="a.md",
        content="---\ntitle: A\n---\n\n## Observations\n- [fact] old\n\n## Relations\n- depends_on [[B]]\n",
    )
    edit_note(
        connection, vault, "a.md", section="Observations", content="- [fact] new"
    )

    text = (vault / "a.md").read_text(encoding="utf-8")
    assert "- [fact] new" in text
    assert "- [fact] old" not in text
    assert "- depends_on [[B]]" in text
    assert "title: A" in text, "editing a body must not disturb the frontmatter"


def test_edit_append_adds_without_dropping(vault, connection):
    write_note(
        connection,
        vault,
        identifier="a.md",
        content="---\ntitle: A\n---\n\n## Notes\n- [fact] one\n",
    )
    edit_note(connection, vault, "a.md", section="Notes", content="- [fact] two", mode="append")
    text = (vault / "a.md").read_text(encoding="utf-8")
    assert "- [fact] one" in text
    assert "- [fact] two" in text


def test_editing_a_missing_section_fails_without_touching_the_file(vault, connection):
    write_note(connection, vault, identifier="a.md", content="---\ntitle: A\n---\n\n## Notes\nx\n")
    before = (vault / "a.md").read_bytes()
    with pytest.raises(NoteContentError):
        edit_note(connection, vault, "a.md", section="Nope", content="y")
    assert (vault / "a.md").read_bytes() == before


def test_edit_respects_the_revision_guard(vault, connection):
    first = write_note(connection, vault, identifier="a.md", content="---\ntitle: A\n---\n\n## N\nx\n")
    edit_note(connection, vault, "a.md", section="N", content="y")
    with pytest.raises(ChecksumConflict):
        edit_note(
            connection,
            vault,
            "a.md",
            section="N",
            content="z",
            expected_checksum=first.checksum,
        )


def test_move_keeps_identity_and_address_and_changes_only_location(vault, connection):
    created = write_note(
        connection, vault, identifier="notes/a.md", content="---\ntitle: A\n---\nbody\n"
    )
    before = connection.execute("SELECT external_id, permalink FROM entity").fetchone()

    moved = move_note(connection, vault, "notes/a.md", to_path="archive/a.md")

    after = connection.execute("SELECT external_id, permalink, file_path FROM entity").fetchall()
    assert len(after) == 1, "a move must not create a second note"
    assert after[0]["external_id"] == before["external_id"]
    assert after[0]["permalink"] == before["permalink"]
    assert after[0]["file_path"] == "archive/a.md"
    assert moved.external_id == created.external_id

    assert (vault / "archive/a.md").exists()
    assert not (vault / "notes/a.md").exists()


def test_move_records_the_previous_path_in_the_change_log(vault, connection):
    write_note(connection, vault, identifier="a.md", content="# A\n")
    move_note(connection, vault, "a.md", to_path="b.md")

    row = connection.execute(
        "SELECT operation, file_path, prev_file_path FROM change_log "
        "WHERE operation = 'moved'"
    ).fetchone()
    assert row is not None
    assert (row["file_path"], row["prev_file_path"]) == ("b.md", "a.md")


def test_move_refuses_to_overwrite_an_existing_note(vault, connection):
    write_note(connection, vault, identifier="a.md", content="# A\n")
    write_note(connection, vault, identifier="b.md", content="# B\n")
    with pytest.raises(NoteExists):
        move_note(connection, vault, "a.md", to_path="b.md")


def test_delete_removes_the_file_and_the_index(vault, connection):
    write_note(connection, vault, identifier="a.md", content="# A\n")
    remove = delete_note(connection, vault, "a.md")

    assert remove == "a.md"
    assert not (vault / "a.md").exists()
    assert connection.execute("SELECT COUNT(*) FROM entity").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM search_row").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM search_fts").fetchone()[0] == 0


def test_delete_keeps_inbound_edges_unresolved(vault, connection):
    write_note(connection, vault, identifier="a.md", content="- depends_on [[B]]\n")
    write_note(connection, vault, identifier="b.md", content="---\ntitle: B\n---\nbody\n")

    delete_note(connection, vault, "b.md")

    edge = connection.execute(
        "SELECT to_id, to_name FROM relation WHERE to_name = 'B'"
    ).fetchone()
    assert edge is not None
    assert edge["to_id"] is None


def test_index_only_delete_leaves_the_file(vault, connection):
    write_note(connection, vault, identifier="a.md", content="# A\n")
    delete_note(connection, vault, "a.md", keep_file=True)

    assert (vault / "a.md").exists()
    assert connection.execute("SELECT COUNT(*) FROM entity").fetchone()[0] == 0


def test_a_title_shared_by_two_notes_is_ambiguous(vault, connection):
    write_note(connection, vault, identifier="left/a.md", content="---\ntitle: Same\n---\nx\n")
    write_note(connection, vault, identifier="right/a.md", content="---\ntitle: Same\n---\nx\n")

    with pytest.raises(AmbiguousNote):
        delete_note(connection, vault, "Same")


def test_reindexing_after_a_write_is_a_no_op(vault, connection):
    write_note(
        connection,
        vault,
        identifier="a.md",
        content="---\ntitle: A\n---\n- [fact] @valid[2026-01-01,) stable\n",
    )
    from memory.index.project import reindex_vault

    result = reindex_vault(connection, vault)
    assert result.unchanged == 1
    assert result.created == 0
