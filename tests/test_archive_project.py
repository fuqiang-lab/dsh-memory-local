"""The project digest: daily folding, the watermark, and the archive's only pointer file."""

from __future__ import annotations

from datetime import date

import pytest

from memory.archive import paths, project, readme, state
from memory.archive.errors import ArchiveConflict

DAY = date(2026, 12, 7)
NEXT_DAY = date(2026, 12, 8)

V1 = """\
## Decisions

- the cache layer speaks Redis, because the deploy host already runs it

## Current state

- the CLI is wired, the cache adapter is not
"""

V2 = """\
## Decisions

- the cache layer speaks Memcached, because Redis is not reachable from the build host

## Current state

- the CLI and the cache adapter are wired
"""


def _digest(project_dir) -> str:
    return paths.project_document(project_dir).read_text(encoding="utf-8")


def test_the_first_merges_bootstraps_the_digest(tmp_path):
    result = project.merge_project(tmp_path, DAY, V1)

    assert result.created is True
    assert result.changed is True
    assert result.skipped is False
    text = _digest(tmp_path)
    assert text.startswith("---\ntitle: Project\n")
    assert text.count("# Project") == 1
    assert "speaks Redis" in text
    assert state.read_state(tmp_path).project_merged_on == DAY


def test_the_digest_folds_once_per_local_day(tmp_path):
    project.merge_project(tmp_path, DAY, V1)

    second = project.merge_project(tmp_path, DAY, V2)

    assert second.skipped is True
    assert second.changed is False
    # The same day's later decisions wait for tomorrow: the day file already has them.
    assert "speaks Redis" in _digest(tmp_path)

    third = project.merge_project(tmp_path, NEXT_DAY, V2)

    assert third.changed is True
    assert "speaks Memcached" in _digest(tmp_path)
    assert "speaks Redis" not in _digest(tmp_path)
    assert state.read_state(tmp_path).project_merged_on == NEXT_DAY


def test_a_digest_rewrite_keeps_the_previous_version(tmp_path):
    project.merge_project(tmp_path, DAY, V1)

    result = project.merge_project(tmp_path, NEXT_DAY, V2)

    assert result.snapshot == paths.project_snapshot(tmp_path, NEXT_DAY)
    previous = result.snapshot.read_text(encoding="utf-8")
    assert "speaks Redis" in previous
    assert "speaks Redis" not in _digest(tmp_path)


def test_a_hand_edit_of_the_digest_is_not_overwritten(tmp_path):
    first = project.merge_project(tmp_path, DAY, V1)
    path = paths.project_document(tmp_path)
    path.write_text(path.read_text(encoding="utf-8") + "\n- added by hand\n", encoding="utf-8")

    with pytest.raises(ArchiveConflict) as raised:
        project.merge_project(
            tmp_path, NEXT_DAY, V2, expected_checksum=first.checksum
        )

    assert raised.value.actual != first.checksum
    assert "added by hand" in _digest(tmp_path)


def test_force_refolds_on_the_same_day(tmp_path):
    project.merge_project(tmp_path, DAY, V1)

    forced = project.merge_project(tmp_path, DAY, V2, force=True)

    assert forced.changed is True
    assert "speaks Memcached" in _digest(tmp_path)


def test_losing_the_watermark_costs_one_extra_merge_and_nothing_else(tmp_path):
    project.merge_project(tmp_path, DAY, V1)
    before = _digest(tmp_path)
    paths.state_path(tmp_path).unlink()

    result = project.merge_project(tmp_path, DAY, V1)

    assert result.skipped is True  # re-evaluated, but there was nothing to change
    assert _digest(tmp_path) == before
    assert state.read_state(tmp_path).project_merged_on == DAY


def test_a_corrupt_watermark_reads_as_empty_instead_of_blocking(tmp_path):
    paths.state_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    paths.state_path(tmp_path).write_text("{not json", encoding="utf-8")

    assert state.read_state(tmp_path).project_merged_on is None
    assert project.merge_project(tmp_path, DAY, V1).changed is True


def test_the_readme_is_written_once_and_never_overwritten(tmp_path):
    written = readme.ensure_readme(tmp_path)

    assert written is not None
    assert "memory/project.md" in written.read_text(encoding="utf-8")

    edited = written.read_text(encoding="utf-8") + "\n手写补的一行\n"
    written.write_text(edited, encoding="utf-8")

    assert readme.ensure_readme(tmp_path) is None
    assert written.read_text(encoding="utf-8") == edited
