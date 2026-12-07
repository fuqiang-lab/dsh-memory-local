"""The day document: one file per local date, one segment per session.

A day file is a container, not a note. Several conversations land in the same file, each
owning a top-level `# <sessionId>` segment, and merging a session must splice exactly one
segment while leaving every other byte alone. That is not politeness: the same file is read
later by an agent with none of this tooling, so a rewrite that renormalizes an untouched
session is a write nobody asked for, and one that reformats the frontmatter is a write nobody
can undo.

Segments are level-1 headings for a reason. A consolidated session is *structured*: its body
holds `## Decisions`, `## Current state` and friends, and those are exactly the headings an
equal-level split would mistake for a sibling session. One level up, Markdown nesting already
says what we mean -- everything under `# <sessionId>` belongs to that session -- so the
delimiter does not have to be guessed from heading text. The date lives in the frontmatter,
where a heading cannot compete with session headings.

Spans are character offsets because the operation is a splice -- the same reason
`memory.markdown.sections` works in offsets. Scanning is delegated to that module so a `#`
inside a fenced code block is never mistaken for a session heading.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from memory.archive.errors import SegmentError
from memory.markdown.parser import split_frontmatter
from memory.markdown.sections import scan_sections

SEGMENT_LEVEL = 1

# `modified:` is the one frontmatter field a merge touches, and only inside real
# frontmatter: a note whose body happens to contain the word must not be edited.
_MODIFIED_LINE = re.compile(r"^(?P<lead>modified:[ \t]*)(?P<value>.*)$", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class Segment:
    session_id: str
    start_offset: int  # start of the `# <sessionId>` heading line
    body_offset: int  # start of the line after it
    end_offset: int  # start of the next level-2 heading, or end of text
    at_end: bool  # nothing follows this segment in the document


def find_segment(text: str, session_id: str) -> Segment | None:
    """The segment for one session, or None when the day has no record of it yet.

    Two headings for the same session is an error rather than a pick-first: silently
    updating one of them would leave a duplicate carrying the older truth.
    """
    wanted = session_id.strip().casefold()
    if not wanted:
        raise SegmentError("empty session id")

    matches = [
        section
        for section in scan_sections(text)
        if section.level == SEGMENT_LEVEL and section.title.strip().casefold() == wanted
    ]
    if len(matches) > 1:
        raise SegmentError(f"session {session_id!r} appears more than once in the document")
    if not matches:
        return None

    section = matches[0]
    return Segment(
        session_id=section.title.strip(),
        start_offset=section.start_offset,
        body_offset=section.body_offset,
        end_offset=section.end_offset,
        at_end=section.end_offset == len(text),
    )


def render_segment(session_id: str, body: str) -> str:
    """A segment as the document writes it: heading, blank line, body, single newline."""
    heading = f"# {session_id.strip()}"
    clean = body.strip("\n")
    return f"{heading}\n\n{clean}\n" if clean else f"{heading}\n"


def replace_segment(text: str, session_id: str, body: str) -> str:
    """Rewrite one session's body in place, or append the segment when it is new.

    The heading is never rewritten and the surrounding text is never touched, so a merge is
    reversible by putting the previous body back -- which is what the snapshot is for.

    An empty body means every insight in that session was superseded or dropped; the heading
    stays, because a day with a gap in its session numbering reads as data loss.

    A body carrying its own level-1 heading is refused: it would either be read as a new
    session or truncate this one, and demoting it silently would be rewriting a model's
    output. The caller re-asks instead.
    """
    clean = body.strip("\n")
    if clean and any(section.level == SEGMENT_LEVEL for section in scan_sections(clean)):
        raise SegmentError("a session body must not contain a level-1 heading")
    segment = find_segment(text, session_id)

    if segment is None:
        block = render_segment(session_id, body)
        if not text.strip():
            return block
        stripped = text.rstrip("\n")
        return f"{stripped}\n\n{block}"

    if clean:
        separator = "\n" if segment.at_end else "\n\n"
        new_body = f"\n{clean}{separator}"
    else:
        new_body = "" if segment.at_end else "\n"
    return text[: segment.body_offset] + new_body + text[segment.end_offset :]


def touch_modified(text: str, day: date) -> str:
    """Set the frontmatter `modified` field to ``day``, leaving the body untouched.

    Restricted to the frontmatter block, and a no-op when the field or the block is absent:
    the archive is read by tools we do not control, so its frontmatter is not a place to
    invent fields.
    """
    _, body = split_frontmatter(text)
    head = text[: len(text) - len(body)]
    return _MODIFIED_LINE.sub(
        lambda match: f"{match.group('lead')}{day.isoformat()}", head, count=1
    ) + body


def read_body(text: str) -> str:
    """The body a merge reads back: frontmatter and the level-1 title are the document's.

    The digest is handed to a model as *content*, so the heading the model must not rewrite is
    stripped here instead of being trusted to survive its output.
    """
    titles = [section for section in scan_sections(text) if section.level == 1]
    if titles:
        return text[titles[0].end_offset :].strip("\n")
    _, body = split_frontmatter(text)
    return body.strip("\n")


def empty_project_document(day: date) -> str:
    """The first write of the digest: frontmatter, then the title the body hangs off."""
    stamp = day.isoformat()
    return (
        "---\n"
        "title: Project\n"
        "type: archive\n"
        f"created: {stamp}\n"
        f"modified: {stamp}\n"
        "---\n\n"
        "# Project\n"
    )


def replace_body(text: str, body: str) -> str:
    """Replace a document's body, keeping its frontmatter and its level-1 title.

    This is what the digest uses: it has no segments, so its content *is* the body, and the
    title belongs to the document rather than to the text a model is asked to rewrite. A
    document without a title gets the body appended instead of silently losing its head.
    """
    clean = body.strip("\n")
    titles = [section for section in scan_sections(text) if section.level == 1]

    if not titles:
        prefix = text.rstrip("\n")
        return f"{prefix}\n\n{clean}\n" if clean else f"{prefix}\n"

    title = titles[0]
    if not clean:
        return text[: title.body_offset]
    separator = "\n" if title.end_offset == len(text) else "\n\n"
    return (
        text[: title.body_offset]
        + f"\n{clean}{separator}"
        + text[title.end_offset :]
    )


def empty_day_document(day: date) -> str:
    """The first write of a day: frontmatter plain enough for any reader to parse.

    No `# <date>` heading: the date is already the frontmatter title, and a level-1 heading
    here would be indistinguishable from a session segment.
    """
    stamp = day.isoformat()
    return (
        "---\n"
        f"title: {stamp}\n"
        "type: archive\n"
        f"created: {stamp}\n"
        f"modified: {stamp}\n"
        "---\n"
    )
