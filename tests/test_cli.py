"""The CLI is an entrypoint, so it needs its own coverage.

These tests exist because the parser once referenced a handler that a refactor had deleted,
and every other test still passed: nothing outside `cli.py` imports it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import memory
from memory.cli import build_parser, main

SRC = str(Path(memory.__file__).resolve().parent.parent)

EXPECTED_COMMANDS = {
    "context",
    "delete",
    "doctor",
    "edit",
    "embed",
    "graph",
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
        ["graph", "alpha"],
        ["graph", "alpha", "--connected-only", "--limit", "5"],
        ["recent"],
        ["mcp"],
    ]
    for argv in cases:
        assert parser.parse_args(argv) is not None


def run(argv: list[str]) -> int:
    return main(argv)


def child_env() -> dict[str, str]:
    """A child process env with no UTF-8 forcing inherited, and this checkout importable."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTHON")}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [SRC, os.environ.get("PYTHONPATH")]))
    return env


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


def test_context_relation_types_narrows_the_walk(tmp_path: Path, capsys):
    vault = str(tmp_path)
    run(["--vault", vault, "write", "a.md", "--title", "A", "--content",
         "- depends_on [[B]]\n- [note] see [[C]]\n"])
    run(["--vault", vault, "write", "b.md", "--title", "B", "--content", "# B\n"])
    run(["--vault", vault, "write", "c.md", "--title", "C", "--content", "# C\n"])
    capsys.readouterr()

    assert run(["--vault", vault, "context", "a", "--json"]) == 0
    unfiltered = json.loads(capsys.readouterr().out)
    assert sorted(item["title"] for item in unfiltered["related"]) == ["B", "C"]

    assert run(["--vault", vault, "context", "a", "--relation-types", "depends_on",
                "--json"]) == 0
    filtered = json.loads(capsys.readouterr().out)
    assert [item["title"] for item in filtered["related"]] == ["B"]
    assert filtered["relation_types"] == ["depends_on"]


def test_graph_prints_one_project_s_subgraph(tmp_path: Path, capsys):
    vault = str(tmp_path)
    run(["--vault", vault, "write", "alpha/a1.md", "--title", "A1", "--content",
         "- depends_on [[A2]]\n"])
    run(["--vault", vault, "write", "alpha/a2.md", "--title", "A2", "--content", "# A2\n"])
    run(["--vault", vault, "write", "beta/b1.md", "--title", "B1", "--content", "# B1\n"])
    capsys.readouterr()

    assert run(["--vault", vault, "graph", "alpha", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["project"]["name"] == "alpha"
    assert sorted(node["file_path"] for node in payload["nodes"]) == [
        "alpha/a1.md",
        "alpha/a2.md",
    ]
    assert [
        (edge["from_path"], edge["relation_type"], edge["to_path"])
        for edge in payload["edges"]
    ] == [("alpha/a1.md", "depends_on", "alpha/a2.md")]

    # A project with no notes is empty, not an error.
    assert run(["--vault", vault, "graph", "docker", "--json"]) == 0
    empty = json.loads(capsys.readouterr().out)
    assert empty["nodes"] == [] and empty["project"]["name"] == "docker"


def test_a_malformed_temporal_filter_is_refused(tmp_path: Path, capsys):
    code = run(["--vault", str(tmp_path), "search", "x", "--valid-at", "not-a-date"])
    assert code == 2
    assert "unparseable bound" in capsys.readouterr().err


def test_a_redirected_stream_gets_utf8_whatever_the_locale_holds(tmp_path: Path, capsys):
    """A body with a character the locale cannot encode must not kill the process.

    Python encodes a redirected stdout with the locale codec. On a `cp936`/`gbk` host a
    note containing an emoji therefore used to raise `UnicodeEncodeError`, exit 1, and
    hand back an empty document -- while the same note read fine on a UTF-8 console.
    This runs the real entrypoint in a child process because in-process capture does not
    reproduce a locale-encoded stream.
    """
    vault = tmp_path
    (vault / "notes").mkdir()
    (vault / "notes" / "emoji.md").write_text(
        "# Emoji\n\n- [fact] 缓存用 Redis 🚀 上线即生效\n", encoding="utf-8"
    )
    assert run(["--vault", str(vault), "reindex"]) == 0
    capsys.readouterr()

    # Drop any UTF-8 forcing this test process inherited; the bug needed both absent.
    completed = subprocess.run(
        [sys.executable, "-m", "memory.cli", "--vault", str(vault), "read", "notes/emoji.md", "--json"],
        capture_output=True,
        env=child_env(),
        check=False,
    )

    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    payload = json.loads(completed.stdout.decode("utf-8"))
    assert "🚀" in payload["observations"][0]["content"]


def test_a_piped_body_is_read_as_utf8(tmp_path: Path):
    """Stdin is the other half of the codec problem, and the more dangerous one.

    Windows decodes a redirected stdin with the locale codec *and* `surrogateescape`, so
    a UTF-8 body was not rejected -- it became lone surrogates that only failed later, at
    the UTF-8 encode inside the write path, leaving no file behind.
    """
    body = "# 标题\n\n- [fact] 缓存用 Redis 🚀 上线即生效\n".encode("utf-8")
    completed = subprocess.run(
        [sys.executable, "-m", "memory.cli", "--vault", str(tmp_path), "write", "notes/piped.md"],
        input=body,
        capture_output=True,
        env=child_env(),
        check=False,
    )

    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    assert "created notes/piped.md" in completed.stdout.decode("utf-8")
    written = (tmp_path / "notes" / "piped.md").read_text(encoding="utf-8")
    assert "缓存用 Redis 🚀 上线即生效" in written


def test_a_piped_body_that_is_not_utf8_is_refused_rather_than_mangled(tmp_path: Path):
    """A body we cannot read must be named, not turned into surrogate text.

    Under `surrogateescape` the unreadable bytes survived every check and the failure
    surfaced as `'utf-8' codec can't encode ... surrogates not allowed`, which says
    nothing about the pipe. Refusing at the read keeps the note absent and the reason
    true.
    """
    completed = subprocess.run(
        [sys.executable, "-m", "memory.cli", "--vault", str(tmp_path), "write", "notes/gbk.md"],
        input="缓存用 Redis 上线\n".encode("gbk"),
        capture_output=True,
        env=child_env(),
        check=False,
    )

    assert completed.returncode == 2
    assert "stdin is not valid UTF-8" in completed.stderr.decode("utf-8")
    assert "Traceback" not in completed.stderr.decode("utf-8")
    assert not (tmp_path / "notes" / "gbk.md").exists()

