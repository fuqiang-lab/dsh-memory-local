"""The archive's own catalog: which sessions exist, merged or waiting.

The pending journal answers "what is waiting". A repair needs the other half -- a session whose
merge already landed has no journal entry left to name it by.
"""

from __future__ import annotations

from datetime import date

from memory.archive import catalog, pending, paths, writer

DAY = date(2026, 12, 7)
NEXT_DAY = date(2026, 12, 8)

SEGMENT = "## 决策\n\n- 缓存层用 Memcached\n"


def test_a_fresh_archive_has_no_sessions(tmp_path):
    assert catalog.day_documents(tmp_path) == []
    assert catalog.sessions(tmp_path) == []


def test_a_merged_segment_is_listed_so_it_can_be_redone(tmp_path):
    writer.merge_session(tmp_path, DAY, "sess-a", SEGMENT)

    rows = catalog.sessions(tmp_path)

    assert len(rows) == 1
    assert rows[0]["session_id"] == "sess-a"
    assert rows[0]["day"] == "2026-12-07"
    assert rows[0]["merged"] is True
    assert rows[0]["pending"] == 0


def test_waiting_turns_and_merged_segments_are_one_row_per_session(tmp_path):
    writer.merge_session(tmp_path, DAY, "sess-a", SEGMENT)
    pending.append(tmp_path, pending.PendingTurn.record("sess-a", "又改了一处", day=DAY))
    pending.append(tmp_path, pending.PendingTurn.record("sess-b", "还没合并", day=NEXT_DAY))

    rows = {row["session_id"]: row for row in catalog.sessions(tmp_path)}

    assert rows["sess-a"]["merged"] is True
    assert rows["sess-a"]["pending"] == 1
    assert rows["sess-b"]["merged"] is False
    assert rows["sess-b"]["pending"] == 1
    assert rows["sess-b"]["day"] == "2026-12-08"


def test_day_documents_are_ordered_and_machine_files_are_ignored(tmp_path):
    writer.merge_session(tmp_path, NEXT_DAY, "sess-b", SEGMENT)
    writer.merge_session(tmp_path, DAY, "sess-a", SEGMENT)
    (paths.archive_root(tmp_path) / "project.md").write_text("# Project\n", encoding="utf-8")
    (paths.archive_root(tmp_path) / ".state.json").write_text("{}", encoding="utf-8")

    assert [day for day, _ in catalog.day_documents(tmp_path)] == [DAY, NEXT_DAY]
