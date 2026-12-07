"""The CLI is an entrypoint, so it needs its own coverage.

These tests exist because the parser once referenced a handler that a refactor had deleted,
and every other test still passed: nothing outside `cli.py` imports it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from memory.cli import build_parser, main

EXPECTED_COMMANDS = {
    "context",
    "delete",
    "doctor",
    "edit",
    "embed",
    "mcp",
    "move",
    "read",
    "recent",
    "reindex",
    "search",
    "watch",
    "write",
}


def test_every_command_has_a_parser_and_a_handler():
    parser = build_parser()
    choices = parser._subparsers._group_actions[0].choices  # type: ignore[union-attr]
    assert set(choices) == EXPECTED_COMMANDS

    for name, subparser in choices.items():
        action = subparser._defaults.get("handler")
        assert action is not None, f"{name} has no handler"
        assert callable(action), f"{name}'s handler is not callable"


def test_each_command_parses_its_required_arguments():
    parser = build_parser()
    cases = [
        ["reindex"],
        ["read", "a.md"],
        ["search", "text", "--valid-at", "2026-07-28"],
        ["search", "text", "--mode", "hybrid"],
        ["doctor", "--verify"],
        ["watch", "--once"],
        ["write", "a.md", "--content", "x"],
        ["edit", "a.md", "--section", "Notes", "--content", "y"],
        ["move", "a.md", "--to", "b.md"],
        ["delete", "a.md"],
        ["context", "a.md"],
        ["recent"],
        ["mcp"],
    ]
    for argv in cases:
        assert parser.parse_args(argv) is not None


def run(argv: list[str]) -> int:
    return main(argv)


def test_write_then_read_then_delete_round_trips(tmp_path: Path, capsys):
    vault = str(tmp_path)

    assert run(["--vault", vault, "write", "notes/a.md", "--content", "# A\n\n- [fact] cli smoke\n"]) == 0
    assert "created notes/a.md" in capsys.readouterr().out

    assert run(["--vault", vault, "read", "notes/a.md"]) == 0
    assert "cli smoke" in capsys.readouterr().out

    # The same note is reachable by its title, which the write derived from the file name.
    assert run(["--vault", vault, "read", "a"]) == 0
    assert "cli smoke" in capsys.readouterr().out

    assert run(["--vault", vault, "search", "smoke", "--items", "observations"]) == 0
    assert "a.md" in capsys.readouterr().out

    assert run(["--vault", vault, "delete", "notes/a.md"]) == 0
    assert not (tmp_path / "notes/a.md").exists()


def test_a_refused_write_exits_nonzero_without_touching_the_file(tmp_path: Path, capsys):
    vault = str(tmp_path)
    run(["--vault", vault, "write", "a.md", "--content", "# A\n\noriginal\n"])
    capsys.readouterr()

    code = run(["--vault", vault, "write", "a.md", "--content", "# A\n\nclobbered\n"])
    assert code == 2
    assert "already exists" in capsys.readouterr().err
    assert "original" in (tmp_path / "a.md").read_text(encoding="utf-8")


def test_doctor_reports_clean_then_dirty(tmp_path: Path, capsys):
    vault = str(tmp_path)
    run(["--vault", vault, "write", "a.md", "--content", "- [fact] x\n"])
    capsys.readouterr()

    assert run(["--vault", vault, "doctor", "--verify"]) == 0
    assert "index matches files" in capsys.readouterr().out

    (tmp_path / "stray.md").write_text("- [fact] y\n", encoding="utf-8")
    assert run(["--vault", vault, "doctor", "--verify"]) == 1
    assert "not indexed" in capsys.readouterr().out


def test_search_json_is_machine_readable(tmp_path: Path, capsys):
    vault = str(tmp_path)
    run(["--vault", vault, "write", "a.md", "--content", "- [fact] @valid[2026-01-01,) json target\n"])
    capsys.readouterr()

    assert run(["--vault", vault, "search", "target", "--items", "observations", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["row_type"] == "observation"
    assert payload[0]["valid_time"] == "valid [2026-01-01,)"


def test_a_malformed_temporal_filter_is_refused(tmp_path: Path, capsys):
    code = run(["--vault", str(tmp_path), "search", "x", "--valid-at", "not-a-date"])
    assert code == 2
    assert "unparseable bound" in capsys.readouterr().err
