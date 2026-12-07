"""The plugin's settings file and the bridge commands that expose it."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import memory
from memory.store.settings import read_settings, settings_path, write_settings

REPO = Path(memory.__file__).resolve().parents[2]
BRIDGE = REPO / "plugin" / "bridge.py"


def test_settings_round_trip_as_json(tmp_path):
    assert read_settings(tmp_path) == {}

    write_settings(tmp_path, {"archive_model": {"provider": "deepseek", "model": "v4"}})

    assert read_settings(tmp_path)["archive_model"]["model"] == "v4"
    assert settings_path(tmp_path).read_text(encoding="utf-8").startswith("{\n")


def test_a_patch_merges_and_none_removes_a_key(tmp_path):
    write_settings(tmp_path, {"archive_model": {"provider": "a", "model": "b"}, "keep": 1})

    merged = write_settings(tmp_path, {"archive_model": None})

    assert "archive_model" not in merged
    assert merged["keep"] == 1
    assert "archive_model" not in read_settings(tmp_path)


def test_a_corrupt_settings_file_reads_as_empty(tmp_path):
    path = settings_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")

    assert read_settings(tmp_path) == {}
    assert write_settings(tmp_path, {"keep": 1}) == {"keep": 1}


def _run_bridge(command: str, payload: dict, vault: Path) -> dict:
    import os

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(str(REPO / "src") for _ in [0])
    env["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(
        [sys.executable, str(BRIDGE), command, "--vault", str(vault)],
        input=json.dumps(payload).encode("utf-8"),
        capture_output=True,
        env=env,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    return json.loads(completed.stdout.decode("utf-8"))


def test_the_bridge_reads_and_writes_the_settings_file(tmp_path):
    written = _run_bridge(
        "settings-write",
        {"settings": {"archive_model": {"provider": "deepseek", "model": "v4-flash"}}},
        tmp_path,
    )

    assert written["settings"]["archive_model"]["model"] == "v4-flash"
    assert _run_bridge("settings-read", {}, tmp_path)["settings"]["archive_model"]["provider"] == "deepseek"
