"""Streams that are not a console must speak UTF-8, in both directions.

These tests exist because the bug they cover is invisible on the paths the rest of the
suite takes: pytest replaces `sys.stdout`, so the entrypoints never see a locale-encoded
stream, and the failure only appears when a real pipe is involved.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import memory
from memory.stdio import utf8_when_redirected

REPO = Path(memory.__file__).resolve().parents[2]
BRIDGE = REPO / "plugin" / "bridge.py"


class FakeStream:
    """A stream that records how it was reconfigured."""

    def __init__(self, *, tty: bool) -> None:
        self.tty = tty
        self.calls: list[dict[str, str]] = []

    def isatty(self) -> bool:
        return self.tty

    def reconfigure(self, **kwargs: str) -> None:
        self.calls.append(kwargs)


def install(monkeypatch, *, tty: bool) -> tuple[FakeStream, FakeStream, FakeStream]:
    stdin, stdout, stderr = FakeStream(tty=tty), FakeStream(tty=tty), FakeStream(tty=tty)
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)
    return stdin, stdout, stderr


def test_a_console_keeps_its_own_codec(monkeypatch):
    stdin, stdout, stderr = install(monkeypatch, tty=True)

    utf8_when_redirected()

    assert (stdin.calls, stdout.calls, stderr.calls) == ([], [], [])


def test_a_pipe_gets_utf8_and_stdin_also_gets_strict_errors(monkeypatch):
    stdin, stdout, stderr = install(monkeypatch, tty=False)

    utf8_when_redirected()

    assert stdout.calls == [{"encoding": "utf-8"}]
    assert stderr.calls == [{"encoding": "utf-8"}]
    # Without `errors="strict"` the inherited `surrogateescape` turns unreadable bytes
    # into surrogates, which is the half-fix this assertion exists to prevent.
    assert stdin.calls == [{"encoding": "utf-8", "errors": "strict"}]


def test_a_stream_without_reconfigure_is_skipped_not_fatal(monkeypatch):
    monkeypatch.setattr(sys, "stdin", sys.__stdin__)
    monkeypatch.setattr(sys, "stdout", sys.__stdout__)
    monkeypatch.setattr(sys, "stderr", sys.__stderr__)

    # Bare objects stand in for pytest's capture and for closed buffers.
    class Minimal:
        def isatty(self) -> bool:
            return False

    for name in ("stdin", "stdout", "stderr"):
        monkeypatch.setattr(sys, name, Minimal())

    utf8_when_redirected()


def child_env() -> dict[str, str]:
    """A child process env with no UTF-8 forcing inherited, and this checkout importable."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTHON")}
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(REPO / "src"), os.environ.get("PYTHONPATH")])
    )
    return env


def test_the_bridge_carries_a_body_with_characters_the_locale_lacks(tmp_path: Path):
    """The plugin's bridge reads its request from a pipe, so it had the same defect.

    Nothing in the plugin path forces the codecs by accident today (`client.mjs` sets
    `PYTHONIOENCODING`), but a direct caller would have hit it: the request JSON is UTF-8
    and the locale handed it back as `gbk`, so the note body arrived as surrogates and
    died at the encode inside the write path.
    """
    payload = json.dumps(
        {
            "identifier": "notes/bridged.md",
            "content": "# 标题\n\n- [fact] 缓存用 Redis 🚀 上线即生效\n",
        },
        ensure_ascii=False,
    ).encode("utf-8")

    completed = subprocess.run(
        [sys.executable, str(BRIDGE), "write", "--vault", str(tmp_path)],
        input=payload,
        capture_output=True,
        env=child_env(),
        check=False,
    )

    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    assert "Traceback" not in completed.stderr.decode("utf-8", "replace")
    result = json.loads(completed.stdout.decode("utf-8"))
    assert result["file_path"] == "notes/bridged.md"
    written = (tmp_path / "notes" / "bridged.md").read_text(encoding="utf-8")
    assert "缓存用 Redis 🚀 上线即生效" in written
