"""The plugin's own settings, kept beside the index rather than in the vault's notes.

This is machine state, not memory: `.memory/` may be deleted at any time, and deleting this
file must cost nothing but the choices it recorded -- a re-read falls back to "not chosen".
That is why it is JSON next to the index instead of a Markdown note: a note would be indexed,
recalled, and shown in the graph, and none of those are true of "which model summarizes
sessions".

Writes merge a patch. `None` removes a key, because "no sidecar model" has to be a real,
recordable answer rather than an absent field a reader has to interpret.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from memory.vault import atomic_write

SETTINGS_FILE = Path(".memory") / "plugin.json"


def settings_path(vault: Path | str) -> Path:
    return Path(vault) / SETTINGS_FILE


def read_settings(vault: Path | str) -> dict[str, Any]:
    """Every recorded setting, or an empty mapping when there is nothing readable.

    A corrupt file reads as empty for the same reason a corrupt index reads as empty: the
    file is deleteable by design, so it must never be able to block the plugin that reads it.
    """
    path = settings_path(vault)
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def write_settings(vault: Path | str, patch: dict[str, Any]) -> dict[str, Any]:
    """Merge a patch into the settings file and return the merged result."""
    current = read_settings(vault)
    for key, value in patch.items():
        if value is None:
            current.pop(key, None)
        else:
            current[key] = value
    rendered = json.dumps(current, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    atomic_write(settings_path(vault), rendered.encode("utf-8"))
    return current
