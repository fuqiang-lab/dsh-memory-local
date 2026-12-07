"""The bridge's archive commands, exercised as the Host uses them: a pipe, one JSON object.

These run the real entrypoint rather than importing it, because the contract being tested is
the process boundary -- argument parsing, stream decoding, and one JSON object back. The
archive commands are also the first ones that do not take a vault, and that is a protocol
change worth pinning down.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import memory

REPO = Path(memory.__file__).resolve().parents[2]
BRIDGE = REPO / "plugin" / "bridge.py"

SEGMENT = """\
## Decisions

- the cache layer speaks Memcached, because Redis is not reachable from the build host

## Current state

- the CLI and the cache adapter are wired
"""


def child_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(REPO / "src"), os.environ.get("PYTHONPATH")])
    )
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_bridge(command: str, payload: dict, *, vault: Path | str | None = None) -> tuple[int, dict]:
    argv = [sys.executable, str(BRIDGE), command]
    if vault is not None:
        argv += ["--vault", str(vault)]
    completed = subprocess.run(
        argv,
        input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        capture_output=True,
        env=child_env(),
        check=False,
    )
    stderr = completed.stderr.decode("utf-8", "replace")
    assert "Traceback" not in stderr, stderr
    body = completed.stdout.decode("utf-8")
    return completed.returncode, json.loads(body) if body.strip() else {}


def test_a_turn_can_be_journalled_without_a_vault(tmp_path):
    code, result = run_bridge(
        "archive-append",
        {"project": str(tmp_path), "session_id": "sess-a", "text": "asked about the cache"},
    )

    assert code == 0
    assert result["status"] == "recorded"
    assert result["pending"] == 1
    # No vault was asked for, and none was created on the way past.
    assert not (tmp_path / ".memory").exists()
    assert (tmp_path / ".agents" / "memory" / ".pending.jsonl").exists()


def test_the_context_carries_both_halves_of_a_merge(tmp_path):
    run_bridge(
        "archive-append",
        {"project": str(tmp_path), "session_id": "sess-a", "text": "asked about the cache"},
    )

    code, result = run_bridge(
        "archive-context", {"project": str(tmp_path), "session_id": "sess-a", "day": "2026-12-07"}
    )

    assert code == 0
    assert result["segment"] == ""
    assert result["pending"] == ["asked about the cache"]
    assert result["watermark"]
    assert result["project_due"] is True


def test_a_merge_lands_the_segment_clears_the_journal_and_writes_the_pointer(tmp_path):
    run_bridge(
        "archive-append",
        {"project": str(tmp_path), "session_id": "sess-a", "text": "asked about the cache"},
    )
    _, context = run_bridge(
        "archive-context", {"project": str(tmp_path), "session_id": "sess-a", "day": "2026-12-07"}
    )

    code, result = run_bridge(
        "archive-merge",
        {
            "project": str(tmp_path),
            "session_id": "sess-a",
            "day": "2026-12-07",
            "body": SEGMENT,
            "expected_checksum": context["checksum"],
            "watermark": context["watermark"],
            "project_body": SEGMENT,
            "project_checksum": context["project_checksum"],
        },
    )

    assert code == 0
    assert result["status"] == "merged"
    assert result["changed"] is True
    assert result["cleared"] == 1
    assert result["readme"].endswith("README.md")
    assert result["project"]["status"] == "folded"

    day_file = tmp_path / ".agents" / "memory" / "2026-12-07.md"
    assert "# sess-a" in day_file.read_text(encoding="utf-8")
    assert (tmp_path / ".agents" / "memory" / "project.md").exists()

    _, after = run_bridge(
        "archive-context", {"project": str(tmp_path), "session_id": "sess-a", "day": "2026-12-07"}
    )
    assert after["pending"] == []
    assert "speaks Memcached" in after["segment"]
    assert after["project_due"] is False


def test_a_stale_checksum_is_reported_as_a_conflict_not_a_failure(tmp_path):
    run_bridge(
        "archive-merge",
        {
            "project": str(tmp_path),
            "session_id": "sess-a",
            "day": "2026-12-07",
            "body": SEGMENT,
        },
    )
    day_file = tmp_path / ".agents" / "memory" / "2026-12-07.md"
    day_file.write_text(day_file.read_text(encoding="utf-8") + "\n- by hand\n", encoding="utf-8")

    code, result = run_bridge(
        "archive-merge",
        {
            "project": str(tmp_path),
            "session_id": "sess-a",
            "day": "2026-12-07",
            "body": "## Decisions\n\n- rewritten\n",
            "expected_checksum": "0" * 64,
        },
    )

    assert code == 0
    assert result["status"] == "conflict"
    assert result["actual"] != result["expected"]
    assert "by hand" in day_file.read_text(encoding="utf-8")


def test_a_turn_recorded_during_a_merge_is_not_cleared_by_it(tmp_path):
    run_bridge(
        "archive-append",
        {"project": str(tmp_path), "session_id": "sess-a", "text": "first"},
    )
    _, context = run_bridge(
        "archive-context", {"project": str(tmp_path), "session_id": "sess-a", "day": "2026-12-07"}
    )
    # The user keeps talking while the model is thinking.
    run_bridge(
        "archive-append",
        {"project": str(tmp_path), "session_id": "sess-a", "text": "second"},
    )

    _, result = run_bridge(
        "archive-merge",
        {
            "project": str(tmp_path),
            "session_id": "sess-a",
            "day": "2026-12-07",
            "body": SEGMENT,
            "watermark": context["watermark"],
        },
    )

    assert result["cleared"] == 1
    _, after = run_bridge(
        "archive-context", {"project": str(tmp_path), "session_id": "sess-a", "day": "2026-12-07"}
    )
    assert after["pending"] == ["second"]


def test_a_forced_merge_refolds_a_digest_that_is_already_folded(tmp_path):
    run_bridge(
        "archive-merge",
        {
            "project": str(tmp_path),
            "session_id": "sess-a",
            "day": "2026-12-07",
            "body": SEGMENT,
            "project_body": SEGMENT,
        },
    )

    # Same day, not due: the digest is skipped unless the caller forces it.
    _, skipped = run_bridge(
        "archive-merge",
        {
            "project": str(tmp_path),
            "session_id": "sess-a",
            "day": "2026-12-07",
            "body": SEGMENT,
            "project_body": "## Decisions\n\n- rewritten after a repair\n",
        },
    )
    assert skipped["project"]["status"] == "unchanged"

    _, forced = run_bridge(
        "archive-merge",
        {
            "project": str(tmp_path),
            "session_id": "sess-a",
            "day": "2026-12-07",
            "body": SEGMENT,
            "project_body": "## Decisions\n\n- rewritten after a repair\n",
            "force": True,
        },
    )
    assert forced["project"]["status"] == "folded"
    digest = (tmp_path / ".agents" / "memory" / "project.md").read_text(encoding="utf-8")
    assert "rewritten after a repair" in digest


def test_a_vault_command_still_requires_a_vault():
    code, _ = run_bridge("overview", {})

    assert code != 0
