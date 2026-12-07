"""Split a note into embeddable chunks.

Chunking is where semantic retrieval gains or loses its precision. Splitting on paragraph
boundaries keeps each chunk about one thing; splitting mid-sentence produces embeddings of
half a thought that match nothing well.

Headings are kept with their body, because "## Observations" followed by three facts means
something different from the same three facts under no heading at all.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

DEFAULT_MAX_CHARS = 800
DEFAULT_MIN_CHARS = 80

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE = re.compile(r"^\s*(?:```|~~~)")


@dataclass(frozen=True, slots=True)
class Chunk:
    ord: int
    text: str


def _blocks(body: str) -> list[str]:
    """Paragraph-level blocks, with headings folded into the block beneath them."""
    blocks: list[str] = []
    pending: list[str] = []
    in_fence = False

    def flush() -> None:
        if pending:
            text = "\n".join(pending).strip()
            if text:
                blocks.append(text)
            pending.clear()

    for raw in body.splitlines():
        if _FENCE.match(raw):
            in_fence = not in_fence
            pending.append(raw)
            continue
        if not in_fence and _HEADING.match(raw):
            flush()
            pending.append(raw)
            continue
        if not raw.strip() and not in_fence:
            flush()
            continue
        pending.append(raw)
    flush()
    return blocks


def _split_long(text: str, max_chars: int) -> list[str]:
    """Break an oversized block, preferring line breaks and then hard cuts."""
    if len(text) <= max_chars:
        return [text]

    pieces: list[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        if len(current) + len(line) <= max_chars:
            current += line
            continue
        if current.strip():
            pieces.append(current.strip())
        if len(line) <= max_chars:
            current = line
            continue
        # A single line longer than the budget: cut it, and keep going.
        remaining = line
        while len(remaining) > max_chars:
            pieces.append(remaining[:max_chars].strip())
            remaining = remaining[max_chars:]
        current = remaining
    if current.strip():
        pieces.append(current.strip())
    return pieces


def chunk_body(
    body: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    min_chars: int = DEFAULT_MIN_CHARS,
) -> list[Chunk]:
    """Turn a note body into ordered chunks.

    Small blocks are merged forward rather than emitted alone: a stray one-line block
    embeds poorly and mostly adds noise to the index. Merging stops at a heading, though --
    two sections are two topics, and welding them into one vector makes the chunk match
    neither well.
    """
    chunks: list[Chunk] = []
    buffer = ""

    def flush() -> None:
        nonlocal buffer
        if buffer:
            chunks.append(Chunk(ord=len(chunks), text=buffer))
            buffer = ""

    for block in _blocks(body):
        starts_section = _HEADING.match(block.splitlines()[0]) is not None
        for piece in _split_long(block, max_chars):
            if not buffer:
                buffer = piece
            elif starts_section or len(buffer) + len(piece) + 2 > max_chars:
                flush()
                buffer = piece
            else:
                buffer = f"{buffer}\n\n{piece}"

    if buffer and (len(buffer) >= min_chars or chunks):
        flush()
    elif buffer:
        # A note too short to bother merging is still a note.
        flush()

    return chunks
