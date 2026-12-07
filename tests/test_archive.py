"""The project archive: segment splicing, the checksum guard, and the crash journal."""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta

import pytest

from memory.archive import document, paths, pending, writer
from memory.archive.errors import ArchiveConflict, SegmentError

DAY = date(2026, 12, 7)
NEXT_DAY = date(2026, 12, 8)

REDIS = """\
- [decision] the cache layer speaks Redis
- [constraint] the deploy host has no Docker
"""

MEMCACHED = """\
- [decision] the cache layer speaks Memcached
- [constraint] the deploy host has no Docker
"""


def _read(project, day=DAY) -> str:
    return paths.day_document(project, day).read_text(encoding="utf-8")


def test_two_sessions_share_one_day_without_touching_each_other(tmp_path):
    writer.merge_session(tmp_path, DAY, "sess-a", REDIS)
    before = _read(tmp_path)

    writer.merge_session(tmp_path, DAY, "sess-b", "- [decision] the CLI stays dependency-free\n")
    after = _read(tmp_path)

    assert after.count("# sess-a") == 1
    assert after.count("# sess-b") == 1
    # The first session's bytes are untouched, not rewritten to an equal-looking value.
    assert after.startswith(before.rstrip("\n"))
    assert "- [decision] the CLI stays dependency-free" in after


def test_merging_the_same_body_twice_changes_nothing(tmp_path):
    first = writer.merge_session(tmp_path, DAY, "sess-a", REDIS)
    once = _read(tmp_path)

    second = writer.merge_session(tmp_path, DAY, "sess-a", REDIS)

    assert _read(tmp_path) == once
    assert second.checksum == first.checksum
    assert second.changed is False
    # Idempotence includes the history: no rewrite means nothing to undo.
    history = paths.history_dir(tmp_path)
    assert not history.exists() or not list(history.iterdir())


def test_a_superseded_decision_is_replaced_in_place_and_recoverable(tmp_path):
    writer.merge_session(tmp_path, DAY, "sess-a", REDIS)

    writer.merge_session(tmp_path, DAY, "sess-a", MEMCACHED)

    text = _read(tmp_path)
    assert "- [decision] the cache layer speaks Memcached" in text
    assert "Redis" not in text
    assert text.count("# sess-a") == 1

    snapshot = paths.session_snapshot(tmp_path, DAY, "sess-a").read_text(encoding="utf-8")
    assert "Redis" in snapshot


def test_a_hand_edit_refuses_the_merge_instead_of_being_overwritten(tmp_path):
    result = writer.merge_session(tmp_path, DAY, "sess-a", REDIS)
    path = paths.day_document(tmp_path, DAY)
    edited = path.read_text(encoding="utf-8") + "\n- [note] added by hand\n"
    path.write_text(edited, encoding="utf-8")

    with pytest.raises(ArchiveConflict) as raised:
        writer.merge_session(
            tmp_path, DAY, "sess-a", MEMCACHED, expected_checksum=result.checksum
        )

    assert raised.value.actual != result.checksum
    assert "added by hand" in path.read_text(encoding="utf-8")
    assert "Redis" in path.read_text(encoding="utf-8")


def test_a_heading_inside_a_fence_is_not_a_session(tmp_path):
    body = "- [decision] keep it\n\n```markdown\n# sess-b\n```\n"
    writer.merge_session(tmp_path, DAY, "sess-a", body)

    writer.merge_session(tmp_path, DAY, "sess-b", "- [decision] separate\n")

    text = _read(tmp_path)
    assert text.count("# sess-a") == 1
    assert "```markdown\n# sess-b\n```" in text


def test_an_ambiguous_session_id_is_an_error(tmp_path):
    path = paths.day_document(tmp_path, DAY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# sess-a\n\nfirst\n\n# sess-a\n\nsecond\n", encoding="utf-8")

    with pytest.raises(SegmentError):
        document.find_segment(path.read_text(encoding="utf-8"), "sess-a")


def test_a_body_with_its_own_level_one_heading_is_refused(tmp_path):
    """It would be read as another session or truncate this one; re-asking beats rewriting."""
    with pytest.raises(SegmentError):
        writer.merge_session(tmp_path, DAY, "sess-a", "# Decisions\n\n- stray top-level heading\n")


def test_pending_turns_survive_a_truncated_tail_line(tmp_path):
    first = pending.PendingTurn.record("sess-a", "asked about the cache", day=DAY)
    second = pending.PendingTurn.record("sess-b", "asked about the CLI", day=DAY)
    pending.append(tmp_path, first)
    pending.append(tmp_path, second)

    path = paths.pending_path(tmp_path)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write('{"session_id": "sess-a", "day": "2026-12-0')

    turns = pending.read(tmp_path)
    assert [turn.text for turn in turns] == ["asked about the cache", "asked about the CLI"]
    assert pending.sessions(tmp_path) == ["sess-a", "sess-b"]


def test_clearing_pending_leaves_other_sessions_alone(tmp_path):
    pending.append(tmp_path, pending.PendingTurn.record("sess-a", "one", day=DAY))
    pending.append(tmp_path, pending.PendingTurn.record("sess-b", "two", day=DAY))

    assert pending.clear(tmp_path, "sess-a") == 1
    assert [turn.text for turn in pending.read(tmp_path)] == ["two"]


def test_history_keeps_the_newest_snapshots_and_drops_the_rest(tmp_path):
    directory = paths.history_dir(tmp_path)
    directory.mkdir(parents=True)
    start = datetime(2026, 12, 1, 12, 0, 0)
    for index in range(12):
        snapshot = directory / f"2026-12-{index + 1:02d}.sess-x.md"
        snapshot.write_text(f"version {index}\n", encoding="utf-8")
        stamp = (start + timedelta(hours=index)).timestamp()
        os.utime(snapshot, (stamp, stamp))

    removed = paths.prune_history(directory, keep=10)

    remaining = sorted(item.name for item in directory.iterdir())
    assert len(remaining) == 10
    assert "2026-12-01.sess-x.md" in {item.name for item in removed}
    assert remaining[-1] == "2026-12-12.sess-x.md"


def test_a_new_day_starts_its_own_document(tmp_path):
    writer.merge_session(tmp_path, DAY, "sess-a", REDIS)
    writer.merge_session(tmp_path, NEXT_DAY, "sess-a", "- [decision] next day\n")

    first = _read(tmp_path)
    assert "Redis" in first
    assert "next day" not in first
    assert "next day" in _read(tmp_path, NEXT_DAY)


def test_the_day_document_stays_plain_markdown(tmp_path):
    writer.merge_session(tmp_path, DAY, "sess-a", REDIS)
    text = _read(tmp_path)

    assert text.startswith("---\ntitle: 2026-12-07\n")
    assert text.count("modified: 2026-12-07") == 1
    # Nothing machine-private leaks into the file a migrant reads: no checksums, no markers.
    assert "checksum" not in text
    assert "dsh-memory-local:seq" not in text
