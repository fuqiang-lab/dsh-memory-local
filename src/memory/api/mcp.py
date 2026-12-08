"""Model Context Protocol adapter.

The protocol SDK is an optional dependency: it is large, and it is only needed by a process
that actually speaks the protocol. The tools themselves live in ``tools.py`` and carry no
SDK import, so this module is the only place that knows MCP exists.

Behaviour hints are attached to each tool because an agent choosing between them otherwise
has to try things to discover which one destroys data.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from memory.api import tools
from memory import vault as notes

INSTRUCTIONS = """\
Local-first Markdown memory. Notes are files on disk and the index is derived from them.

Read before writing: `note_read` returns a checksum, and passing it back as
`expected_checksum` makes a write or edit fail instead of overwriting someone else's change.
Search before creating: `note_search` finds existing notes, `note_context` shows what a note
connects to, and `note_recent` shows what changed lately.
"""


def _require_sdk() -> Any:
    try:
        import mcp  # noqa: F401
    except ImportError as error:
        raise RuntimeError(
            "the mcp package is not installed; run: uv pip install -e '.[mcp]'"
        ) from error
    import mcp.server.fastmcp as fastmcp

    return fastmcp


def translate_errors(action: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Turn domain refusals into results an agent can act on.

    A checksum conflict and a missing note mean different things -- re-read versus create --
    so the kind of refusal is carried through rather than flattened into "failed". Kept at
    module level so it can be tested without the protocol SDK installed.
    """
    try:
        return action()
    except notes.ChecksumConflict as error:
        return {
            "error": "checksum_conflict",
            "message": str(error),
            "expected": error.expected,
            "actual": error.actual,
            "hint": "re-read the note and retry with its current checksum",
        }
    except notes.NoteNotFound as error:
        return {"error": "not_found", "message": str(error)}
    except notes.NoteExists as error:
        return {
            "error": "already_exists",
            "message": str(error),
            "hint": "pass overwrite=true to replace it",
        }
    except notes.AmbiguousNote as error:
        return {
            "error": "ambiguous",
            "message": str(error),
            "hint": "identify the note by path or permalink",
        }
    except notes.NoteError as error:
        return {"error": "refused", "message": str(error)}


def build_server(vault_root: Path) -> Any:
    """Create an MCP server exposing the memory tools for one vault."""
    fastmcp = _require_sdk()
    server = fastmcp.FastMCP(name="memory", instructions=INSTRUCTIONS)
    root = Path(vault_root)

    def guarded(action: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        return translate_errors(action)

    @server.tool(annotations={"readOnlyHint": True})
    def note_read(identifier: str) -> dict[str, Any]:
        """Read one note: its Markdown, observations, relations, and checksum."""
        return guarded(lambda: tools.note_read(root, identifier))

    @server.tool(
        annotations={"destructiveHint": False, "idempotentHint": True}
    )
    def note_write(
        content: str,
        identifier: str | None = None,
        title: str | None = None,
        directory: str | None = None,
        note_type: str | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        overwrite: bool = False,
        expected_checksum: str | None = None,
    ) -> dict[str, Any]:
        """Create or replace a note. Give a path, or a title and directory."""
        return guarded(
            lambda: tools.note_write(
                root,
                content=content,
                identifier=identifier,
                title=title,
                directory=directory,
                note_type=note_type,
                tags=tags,
                metadata=metadata,
                overwrite=overwrite,
                expected_checksum=expected_checksum,
            )
        )

    @server.tool(annotations={"destructiveHint": True, "idempotentHint": True})
    def note_edit(
        identifier: str,
        section: str,
        content: str,
        mode: str = "replace",
        expected_checksum: str | None = None,
    ) -> dict[str, Any]:
        """Change one section of a note, leaving the rest untouched."""
        return guarded(
            lambda: tools.note_edit(
                root,
                identifier,
                section=section,
                content=content,
                mode=mode,
                expected_checksum=expected_checksum,
            )
        )

    @server.tool(annotations={"readOnlyHint": True})
    def note_search(
        query: str | None = None,
        mode: str = "text",
        items: list[str] | None = None,
        note_types: list[str] | None = None,
        categories: list[str] | None = None,
        since: str | None = None,
        valid_at: str | None = None,
        valid_overlaps: str | None = None,
        time_kind: str | None = None,
        limit: int = 10,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search notes, observations, and relations; supports validity-time filters."""
        return guarded(
            lambda: tools.note_search(
                root,
                query=query,
                mode=mode,
                items=items,
                note_types=note_types,
                categories=categories,
                since=since,
                valid_at=valid_at,
                valid_overlaps=valid_overlaps,
                time_kind=time_kind,
                limit=limit,
                offset=offset,
            )
        )

    @server.tool(annotations={"readOnlyHint": True})
    def note_context(
        identifier: str,
        depth: int = 1,
        since: str | None = None,
        max_related: int = 10,
        relation_types: list[str] | None = None,
    ) -> dict[str, Any]:
        """Follow the graph from a note: what it points at, and what points at it."""
        return guarded(
            lambda: tools.note_context(
                root,
                identifier,
                depth=depth,
                since=since,
                max_related=max_related,
                relation_types=relation_types,
            )
        )

    @server.tool(annotations={"readOnlyHint": True})
    def note_graph(
        project: str,
        limit: int | None = None,
        offset: int = 0,
        connected_only: bool = False,
        relation_types: list[str] | None = None,
    ) -> dict[str, Any]:
        """One project's subgraph: its notes and the edges between them.

        Unlike context, this does not start from a note -- it reports every note the
        project holds and every relation those notes declare, so it answers "what does
        this project look like" rather than "what is near this note".
        """
        return guarded(
            lambda: tools.project_graph(
                root,
                project,
                limit=limit,
                offset=offset,
                connected_only=connected_only,
                relation_types=relation_types,
            )
        )

    @server.tool(annotations={"readOnlyHint": True})
    def note_recent(
        since: str | None = None,
        limit: int = 20,
        operations: list[str] | None = None,
    ) -> dict[str, Any]:
        """What changed lately, from the change journal."""
        return guarded(
            lambda: tools.note_recent(
                root, since=since, limit=limit, operations=operations
            )
        )

    @server.tool(annotations={"destructiveHint": False, "idempotentHint": True})
    def note_move(identifier: str, to_path: str) -> dict[str, Any]:
        """Relocate a note; its identity and permalink survive the move."""
        return guarded(lambda: tools.note_move(root, identifier, to_path=to_path))

    @server.tool(annotations={"destructiveHint": True})
    def note_delete(identifier: str, keep_file: bool = False) -> dict[str, Any]:
        """Remove a note from disk and from the index."""
        return guarded(
            lambda: tools.note_delete(root, identifier, keep_file=keep_file)
        )

    @server.tool(annotations={"readOnlyHint": True})
    def note_doctor(verify: bool = False) -> dict[str, Any]:
        """Report drift between the files and the index."""
        return guarded(lambda: tools.note_doctor(root, verify=verify))

    return server


def serve(vault_root: Path) -> None:
    """Run the MCP server over stdio."""
    server = build_server(vault_root)
    server.run()


def describe() -> str:
    """A JSON description of the tool surface, for documentation and tests."""
    return json.dumps(
        {
            "tools": [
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
        },
        indent=2,
    )
