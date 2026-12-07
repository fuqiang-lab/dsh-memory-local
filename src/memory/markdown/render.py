"""Render a note's final bytes.

The service derives the note once and writes exactly what it derived. Nothing downstream
re-renders, so the file, the response, and the projection cannot disagree about what was
accepted.

Frontmatter is merged rather than replaced: a key the note already carries survives a body
rewrite unless the incoming content or an explicit argument sets it. Removing a key is a
deliberate act on the frontmatter, not a side effect of writing a new body.
"""

from __future__ import annotations

from typing import Any

import yaml

from memory.markdown.parser import split_frontmatter

_PERMALINK_KEY = "permalink"


def render_document(frontmatter: dict[str, Any], body: str) -> str:
    """Assemble the note's text: frontmatter fence, blank line, body."""
    trimmed = body.strip("\n")
    if frontmatter:
        header = yaml.safe_dump(
            frontmatter,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        ).rstrip("\n")
        document = f"---\n{header}\n---\n"
        if trimmed:
            document += f"\n{trimmed}\n"
        return document
    return f"{trimmed}\n" if trimmed else ""


def merge_frontmatter(
    existing: dict[str, Any],
    incoming: dict[str, Any],
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Layer overrides over incoming over existing, preserving key order.

    Order is preserved because a frontmatter block that reshuffles itself on every write
    makes every diff of the note meaningless.
    """
    merged: dict[str, Any] = dict(existing)
    merged.update(incoming)
    for key, value in (overrides or {}).items():
        if value is None:
            continue
        merged[key] = value
    return merged


def body_of(text: str) -> str:
    """The note's body, without its frontmatter."""
    _, body = split_frontmatter(text)
    return body


def with_permalink(frontmatter: dict[str, Any], permalink: str) -> dict[str, Any]:
    """Make the note's address explicit in its own frontmatter.

    The address is derived once and then lives in the file. That way a retitle cannot
    silently move every link that points at this note, and a reindex has no reason to
    derive a new one.
    """
    updated = dict(frontmatter)
    updated[_PERMALINK_KEY] = permalink
    return updated
