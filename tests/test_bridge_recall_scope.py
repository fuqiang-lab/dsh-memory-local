"""The plugin's briefing across a vault that has more than one project.

The plugin writes to ``sessions/`` and ``captures/`` and reads knowledge from ``notes/``.
Under the bare default rule each top-level directory is its own project, which would cut
the briefing off from its own checkpoints and cut a checkpoint off from the note it
belongs to. These tests pin the merge that prevents it, and pin that a directory the
plugin knows nothing about stays separate.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import memory

REPO = Path(memory.__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "plugin"))

from memory.index.project import reindex_vault  # noqa: E402
from memory.store.db import connect, index_path  # noqa: E402


def load_bridge():
    spec = importlib.util.spec_from_file_location("bridge", REPO / "plugin" / "bridge.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def note(tmp_path: Path, relative: str, body: str) -> None:
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def build_vault(tmp_path: Path) -> None:
    note(tmp_path, "notes/task.md", "---\ntitle: Task One\ntype: task\n---\n- [goal] ship it\n")
    note(
        tmp_path,
        "sessions/s1.md",
        "---\ntitle: Session One\ntype: session\n---\n- [note] checkpoint\n",
    )
    note(
        tmp_path,
        "captures/remember-1.md",
        "---\ntitle: Remembered\n---\n- [note] keep this\n",
    )
    note(tmp_path, "work/w.md", "---\ntitle: Work\ntype: task\n---\n- [goal] other\n")


def test_the_briefing_merges_its_own_directories_into_one_project(tmp_path: Path):
    build_vault(tmp_path)
    bridge = load_bridge()

    # The briefing writes the merge, so the index files notes the way the briefing reads.
    bridge.command_recall(tmp_path, {})

    connection = connect(index_path(tmp_path))
    try:
        reindex_vault(connection, tmp_path)
        rows = connection.execute(
            "SELECT e.file_path, p.name FROM entity e JOIN project p ON p.id = e.project_id "
            "ORDER BY e.file_path"
        ).fetchall()
    finally:
        connection.close()

    assert [tuple(row) for row in rows] == [
        ("captures/remember-1.md", ""),
        ("notes/task.md", ""),
        ("sessions/s1.md", ""),
        ("work/w.md", "work"),
    ]


def test_the_briefing_sees_tasks_across_its_merged_directories(tmp_path: Path):
    build_vault(tmp_path)
    bridge = load_bridge()
    bridge.command_recall(tmp_path, {})

    connection = connect(index_path(tmp_path))
    try:
        reindex_vault(connection, tmp_path)
    finally:
        connection.close()

    result = bridge.command_recall(tmp_path, {})
    titles = [task["title"] for task in result["active_tasks"]]

    # The task note comes from the merged project. The unrelated `work` project is a
    # different project, so its task must not appear.
    assert titles == ["Task One"]
    assert [item["file_path"] for item in result["recent"]] == [
        "sessions/s1.md",
        "notes/task.md",
        "captures/remember-1.md",
    ]
    assert [item["title"] for item in result["checkpoints"]] == ["Session One"]


def test_an_explicit_config_is_not_overwritten(tmp_path: Path):
    memory_dir = tmp_path / ".memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    (memory_dir / "config.toml").write_text('[projects]\nnotes = ["notes"]\n', encoding="utf-8")
    build_vault(tmp_path)
    bridge = load_bridge()

    bridge.command_recall(tmp_path, {})

    # The user's answer to "where is knowledge filed" wins over the plugin's guess.
    assert (memory_dir / "config.toml").read_text(encoding="utf-8") == (
        '[projects]\nnotes = ["notes"]\n'
    )


def test_a_vault_without_the_plugin_directories_reads_every_project(tmp_path: Path):
    note(tmp_path, "notes/a.md", "---\ntitle: A\ntype: task\n---\n- [goal] a\n")
    bridge = load_bridge()

    connection = connect(index_path(tmp_path))
    try:
        reindex_vault(connection, tmp_path)
        scope = bridge._recall_scope(connection, tmp_path)
    finally:
        connection.close()

    # Nothing to merge means no filter, so a vault the plugin cannot classify still
    # produces a briefing instead of an empty one.
    assert scope is None
    assert not (tmp_path / ".memory" / "config.toml").exists()