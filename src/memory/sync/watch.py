"""Watch a vault and keep the index converged.

The watcher's only job is turning filesystem noise into a list of paths. It does not decide
what an event means: reconciliation re-reads whatever is on disk, so a stale or duplicated
event costs one wasted projection instead of a wrong index.

The filter is not an optimization. The index database lives inside the vault it watches, so
without filtering out everything that is not a note, writing to the index would wake the
watcher which would write to the index.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from memory.sync.reconcile import ReindexResult, reconcile_paths, vault_relative

try:  # pragma: no cover - exercised by the integration test, absent by design otherwise
    from watchfiles import watch as _watch
except ImportError:  # pragma: no cover
    _watch = None


@dataclass(frozen=True, slots=True)
class WatchOutcome:
    """One reconciliation pass triggered by the filesystem."""

    paths: tuple[str, ...]
    result: ReindexResult

    @property
    def changed(self) -> bool:
        return bool(self.result.created or self.result.updated or self.result.pruned)


def include(change: object, path: str, vault_root: Path) -> bool:
    """Whether a reported path is a note we care about."""
    return vault_relative(vault_root, path) is not None


def watch_vault(
    connection: sqlite3.Connection,
    vault_root: Path,
    *,
    debounce_ms: int = 400,
    stop: threading.Event | None = None,
    on_reconcile: Callable[[WatchOutcome], None] | None = None,
) -> None:
    """Block, reconciling the index as files change.

    ``debounce_ms`` collapses a burst of events into one pass: an editor saving a file
    usually produces several events for one logical edit, and reprojecting once is both
    cheaper and more accurate than racing several partial reads.
    """
    if _watch is None:  # pragma: no cover
        raise RuntimeError(
            "watchfiles is not installed; run `mem reindex` instead of `mem watch`"
        )

    stop_event = stop or threading.Event()

    def keep(change: object, path: str) -> bool:
        return include(change, path, vault_root)

    for changes in _watch(
        str(vault_root),
        watch_filter=keep,
        debounce=debounce_ms,
        stop_event=stop_event,
    ):
        paths = sorted({path for _, path in changes})
        # Every reported path was already accepted by `keep`, so nothing is filtered twice
        # and reconciliation receives the paths the filesystem actually named.
        if not paths:
            continue
        result = reconcile_paths(connection, vault_root, paths)
        if on_reconcile is not None:
            on_reconcile(WatchOutcome(paths=tuple(paths), result=result))
