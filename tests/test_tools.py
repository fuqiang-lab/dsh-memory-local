"""The agent-facing tools.

These are the functions an MCP or CLI adapter calls, so they are tested directly rather than
through a protocol binding. That keeps the suite runnable without the MCP SDK, which is a
large optional dependency.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from memory.api import mcp as mcp_adapter
from memory.api import tools
from memory.api.mcp import translate_errors


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    return tmp_path


def test_write_then_read_round_trips(vault):
    written = tools.note_write(
        vault,
        content="---\ntitle: Cache\ntype: decision\n---\n- [fact] uses redis\n",
        identifier="notes/cache.md",
    )
    assert written["operation"] == "created"
    assert written["permalink"] == "cache"

    payload = tools.note_read(vault, "cache")
    assert payload["title"] == "Cache"
    assert payload["note_type"] == "decision"
    assert payload["observations"][0]["content"] == "uses redis"
    assert payload["checksum"] == written["checksum"]


def test_the_checksum_a_read_returns_is_accepted_by_a_write(vault):
    first = tools.note_write(vault, content="# A\n\noriginal\n", identifier="a.md")
    payload = tools.note_read(vault, "a.md")

    second = tools.note_write(
        vault,
        content="# A\n\nreplacement\n",
        identifier="a.md",
        expected_checksum=payload["checksum"],
    )
    assert second["operation"] == "updated"
    assert second["checksum"] != first["checksum"]


def test_edit_changes_one_section(vault):
    tools.note_write(
        vault,
        content="---\ntitle: A\n---\n\n## Notes\n- [fact] old\n\n## Other\nkeep\n",
        identifier="a.md",
    )
    tools.note_edit(vault, "a.md", section="Notes", content="- [fact] new")

    payload = tools.note_read(vault, "a.md")
    assert [item["content"] for item in payload["observations"]] == ["new"]
    assert "keep" in payload["body"]


def test_search_returns_structured_results(vault):
    tools.note_write(
        vault,
        content="---\ntitle: A\n---\n- [decision] @effective[2026-07-27,) use memcached\n",
        identifier="a.md",
    )
    result = tools.note_search(vault, query="memcached", items=["observations"])

    assert result["mode_used"] == "text"
    assert result["degraded"] is False
    assert result["results"][0]["metadata"]["category"] == "decision"
    assert result["results"][0]["valid_time"] == "effective [2026-07-27,)"


def test_search_reports_degradation_only_when_it_happened(vault):
    tools.note_write(vault, content="# A\n- [fact] text\n", identifier="a.md")
    result = tools.note_search(vault, query="text", mode="hybrid")
    assert result["mode_requested"] == "hybrid"
    # semantic search is optional; without it the answer still arrives, labelled.
    if result["degraded"]:
        assert result["mode_used"] == "text"


def test_context_follows_relations_both_ways(vault):
    tools.note_write(vault, content="---\ntitle: A\n---\n- depends_on [[B]]\n", identifier="a.md")
    tools.note_write(vault, content="---\ntitle: B\n---\nbody\n", identifier="b.md")

    forward = tools.note_context(vault, "A")
    assert [(item["title"], item["direction"]) for item in forward["related"]] == [
        ("B", "out")
    ]

    backward = tools.note_context(vault, "B")
    assert [(item["title"], item["direction"]) for item in backward["related"]] == [
        ("A", "in")
    ]


def test_context_reports_dangling_links(vault):
    tools.note_write(vault, content="---\ntitle: A\n---\n- blocks [[Later]]\n", identifier="a.md")
    payload = tools.note_context(vault, "A")
    assert [item["to_name"] for item in payload["dangling"]] == ["Later"]


def test_recent_lists_changes_newest_first(vault):
    tools.note_write(vault, content="# A\n", identifier="a.md")
    tools.note_write(vault, content="# B\n", identifier="b.md")

    changes = tools.note_recent(vault, limit=2)["changes"]
    assert [item["file_path"] for item in changes] == ["b.md", "a.md"]


def test_move_keeps_identity(vault):
    created = tools.note_write(vault, content="---\ntitle: A\n---\nbody\n", identifier="notes/a.md")
    moved = tools.note_move(vault, "notes/a.md", to_path="archive/a.md")

    assert moved["external_id"] == created["external_id"]
    assert moved["permalink"] == created["permalink"]
    assert moved["file_path"] == "archive/a.md"


def test_delete_removes_the_file(vault):
    tools.note_write(vault, content="# A\n", identifier="a.md")
    result = tools.note_delete(vault, "a.md")

    assert result["removed"] == "a.md"
    assert not (vault / "a.md").exists()


def test_doctor_reports_clean_and_dirty(vault):
    tools.note_write(vault, content="# A\n- [fact] x\n", identifier="a.md")
    assert tools.note_doctor(vault, verify=True)["clean"] is True

    (vault / "stray.md").write_text("- [fact] y\n", encoding="utf-8")
    report = tools.note_doctor(vault)
    assert report["clean"] is False
    assert report["not_indexed"] == ["stray.md"]


def test_reindex_reports_what_it_did(vault):
    (vault / "a.md").write_text("# A\n- [fact] x\n", encoding="utf-8")
    result = tools.note_reindex(vault)
    assert result["created"] == 1
    assert result["scanned"] == 1


def test_a_missing_note_reads_as_not_found(vault):
    with pytest.raises(tools.notes.NoteNotFound):
        tools.note_read(vault, "nope")


# --- adapter error translation ---------------------------------------------------
#
# These variants exist so an agent can tell "re-read and retry" apart from "create it".
# Flattening them into one failure would make the retry advice wrong half the time.


def test_a_conflict_is_reported_as_a_conflict():
    def action():
        raise tools.notes.ChecksumConflict("stale", expected="aaa", actual="bbb")

    result = translate_errors(action)
    assert result["error"] == "checksum_conflict"
    assert result["expected"] == "aaa"
    assert result["actual"] == "bbb"
    assert "re-read" in result["hint"]


def test_a_missing_note_is_not_reported_as_a_conflict():
    def action():
        raise tools.notes.NoteNotFound("gone")

    assert translate_errors(action)["error"] == "not_found"


def test_an_existing_note_points_at_overwrite():
    def action():
        raise tools.notes.NoteExists("here")

    result = translate_errors(action)
    assert result["error"] == "already_exists"
    assert "overwrite" in result["hint"]


def test_ambiguity_asks_for_a_precise_identifier():
    def action():
        raise tools.notes.AmbiguousNote("two matches")

    assert translate_errors(action)["error"] == "ambiguous"


def test_a_successful_action_passes_through_unchanged():
    assert translate_errors(lambda: {"ok": True}) == {"ok": True}


def test_the_adapter_refuses_with_an_install_hint(monkeypatch, tmp_path):
    import builtins

    real_import = builtins.__import__

    def deny(name, *args, **kwargs):
        if name == "mcp" or name.startswith("mcp."):
            raise ImportError("no mcp")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", deny)
    with pytest.raises(RuntimeError, match=r"uv pip install -e '\.\[mcp\]'"):
        mcp_adapter.build_server(tmp_path)


def test_the_tool_surface_is_the_documented_one():
    import json

    listed = json.loads(mcp_adapter.describe())["tools"]
    assert listed == [
        "note_read",
        "note_write",
        "note_edit",
        "note_search",
        "note_context",
        "note_recent",
        "note_move",
        "note_delete",
        "note_doctor",
    ]
