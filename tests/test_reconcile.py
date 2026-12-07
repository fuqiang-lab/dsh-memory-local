"""Convergence: the index follows the files, and drift is detectable."""

from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path

import pytest

from memory.index.project import reindex_vault
from memory.retrieval.query import SearchQuery
from memory.retrieval.search import search
from memory.store.db import connect, index_path
from memory.sync.reconcile import (
    detect_drift,
    reconcile_paths,
    vault_relative,
)
from memory.sync.watch import watch_vault


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture
def connection(vault: Path):
    conn = connect(index_path(vault))
    yield conn
    conn.close()


def write(vault: Path, relative: str, content: str) -> Path:
    path = vault / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_a_new_file_is_picked_up(vault, connection):
    path = write(vault, "notes/a.md", "---\ntitle: A\n---\n- [fact] hello\n")
    result = reconcile_paths(connection, vault, [str(path)])

    assert result.created == 1
    assert search(connection, SearchQuery(text="hello"))


def test_an_edited_file_is_reprojected(vault, connection):
    path = write(vault, "a.md", "- [fact] before\n")
    reconcile_paths(connection, vault, [str(path)])
    assert search(connection, SearchQuery(text="before"))

    path.write_text("- [fact] after\n", encoding="utf-8")
    result = reconcile_paths(connection, vault, [str(path)])

    assert result.updated == 1
    assert search(connection, SearchQuery(text="after"))
    assert search(connection, SearchQuery(text="before")) == []


def test_a_deleted_file_is_pruned(vault, connection):
    path = write(vault, "a.md", "- [fact] gone soon\n")
    reconcile_paths(connection, vault, [str(path)])

    path.unlink()
    result = reconcile_paths(connection, vault, [str(path)])

    assert result.pruned == 1
    assert connection.execute("SELECT COUNT(*) FROM entity").fetchone()[0] == 0


def test_an_unchanged_file_is_left_alone(vault, connection):
    path = write(vault, "a.md", "- [fact] stable\n")
    reconcile_paths(connection, vault, [str(path)])
    again = reconcile_paths(connection, vault, [str(path)])

    assert again.unchanged == 1
    assert again.created == 0 and again.updated == 0


def test_a_stale_event_for_a_missing_file_deletes_rather_than_creating(vault, connection):
    # The filesystem is the authority, not the event: a path that is gone is gone even if
    # the watcher reported it as added a moment ago.
    result = reconcile_paths(connection, vault, [str(vault / "never-existed.md")])
    assert result.created == 0
    assert result.pruned == 0


def test_non_markdown_and_excluded_directories_are_ignored(vault, connection):
    write(vault, "a.txt", "not a note")
    write(vault, ".memory/index.db", "not a note")
    result = reconcile_paths(
        connection,
        vault,
        [str(vault / "a.txt"), str(vault / ".memory/index.db")],
    )
    assert result.scanned == 0


def test_vault_relative_rejects_paths_outside_the_vault(vault):
    assert vault_relative(vault, vault / "a.md") == "a.md"
    assert vault_relative(vault, vault / "notes" / "b.md") == "notes/b.md"
    assert vault_relative(vault, "C:/somewhere/else.md") is None
    assert vault_relative(vault, vault / "notes" / "c.txt") is None
    assert vault_relative(vault, vault / ".git" / "d.md") is None


def test_doctor_reports_a_clean_index(vault, connection):
    write(vault, "a.md", "- [fact] fine\n")
    reindex_vault(connection, vault)

    report = detect_drift(connection, vault, verify=True)
    assert report.is_clean
    assert report.problems == 0


def test_doctor_reports_an_unindexed_file(vault, connection):
    write(vault, "a.md", "- [fact] indexed\n")
    reindex_vault(connection, vault)
    write(vault, "b.md", "- [fact] added behind the index\n")

    report = detect_drift(connection, vault)
    assert "b.md" in report.not_indexed
    assert report.problems == 1


def test_doctor_reports_a_file_removed_behind_the_index(vault, connection):
    write(vault, "a.md", "- [fact] will vanish\n")
    reindex_vault(connection, vault)
    (vault / "a.md").unlink()

    report = detect_drift(connection, vault)
    assert "a.md" in report.missing_on_disk


def test_only_verify_catches_content_that_changed_without_reindexing(vault, connection):
    path = write(vault, "a.md", "- [fact] original\n")
    reindex_vault(connection, vault)

    # Rewrite the file without telling the index, preserving size so an existence check
    # cannot possibly notice.
    path.write_text("- [fact] tampered\n", encoding="utf-8")

    shallow = detect_drift(connection, vault, verify=False)
    assert shallow.checksum_mismatch == (), "an existence check cannot see this"

    deep = detect_drift(connection, vault, verify=True)
    assert "a.md" in deep.checksum_mismatch
    assert deep.problems == 1


def test_reconciling_repairs_what_verify_reported(vault, connection):
    path = write(vault, "a.md", "- [fact] original\n")
    reindex_vault(connection, vault)
    path.write_text("- [fact] corrected\n", encoding="utf-8")
    assert detect_drift(connection, vault, verify=True).checksum_mismatch

    reconcile_paths(connection, vault, [str(path)])
    assert detect_drift(connection, vault, verify=True).is_clean


def test_doctor_notices_search_rows_that_disagree_with_the_full_text_index(
    vault, connection
):
    write(vault, "a.md", "- [fact] something\n")
    reindex_vault(connection, vault)

    # Orphan a full-text row, which is the state a crash between the two writes leaves.
    row_id = connection.execute("SELECT id FROM search_row LIMIT 1").fetchone()[0]
    connection.execute(
        "INSERT INTO search_fts (rowid, stems) VALUES (?, ?)",
        (row_id + 1000, hashlib.sha256(b"orphan").hexdigest()),
    )
    connection.commit()

    report = detect_drift(connection, vault)
    assert report.search_rows != report.fts_rows
    assert not report.is_clean


def test_the_watcher_indexes_a_note_written_behind_its_back(vault, connection):
    """The wiring, not just the functions: a real filesystem event must converge."""
    observed: list = []
    stop = threading.Event()

    def edit_later() -> None:
        time.sleep(0.5)
        write(vault, "new.md", "---\ntitle: New\n---\n- [fact] appeared\n")

    def watchdog() -> None:
        # Fails the test in bounded time instead of hanging the suite.
        if not stop.wait(timeout=15):
            stop.set()

    def on_reconcile(outcome) -> None:
        observed.append(outcome)
        stop.set()

    editor = threading.Thread(target=edit_later, daemon=True)
    guard = threading.Thread(target=watchdog, daemon=True)
    editor.start()
    guard.start()
    try:
        watch_vault(connection, vault, debounce_ms=100, stop=stop, on_reconcile=on_reconcile)
    finally:
        stop.set()
        editor.join(timeout=5)
        guard.join(timeout=1)

    assert observed, "the watcher never reported a change"
    assert (vault / "new.md").exists()
    assert search(connection, SearchQuery(text="appeared")), "the new note was not indexed"
