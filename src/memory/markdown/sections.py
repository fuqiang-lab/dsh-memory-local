"""Heading-based section spans.

``mem_edit`` changes part of a note, so it needs to know where one section ends and the
next begins. Spans are computed as *character offsets*, not line numbers, because the
edit is a splice into the original text: offsets are what a splice needs, and converting
back and forth through line numbers only adds a way to be off by one.

Headings inside a fenced code block are not headings. A note may well contain a Markdown
example, and treating its `## Comments` as a real section would let an edit land inside
someone's code sample.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_HEADING = re.compile(r"^(?P<hashes>#{1,6})[ \t]+(?P<title>.+?)[ \t]*$")
_FENCE = re.compile(r"^\s*(?:```|~~~)")


class SectionError(ValueError):
    """A section could not be located, or the request named more than one."""


@dataclass(frozen=True, slots=True)
class Section:
    title: str
    level: int
    path: tuple[str, ...]
    start_offset: int  # start of the heading line
    body_offset: int  # start of the line after the heading
    end_offset: int  # start of the heading that closes this section, or end of text

    @property
    def path_label(self) -> str:
        return " > ".join(self.path)


def scan_sections(text: str) -> list[Section]:
    """Every heading in the document, in order, with its body span."""
    headings: list[tuple[int, str, int, int]] = []  # (level, title, start, body_start)
    in_fence = False
    offset = 0

    for line in text.splitlines(keepends=True):
        if _FENCE.match(line):
            in_fence = not in_fence
            offset += len(line)
            continue
        if not in_fence:
            match = _HEADING.match(line.rstrip("\r\n"))
            if match is not None:
                headings.append(
                    (len(match.group("hashes")), match.group("title"), offset, offset + len(line))
                )
        offset += len(line)

    sections: list[Section] = []
    stack: list[tuple[int, str]] = []
    for index, (level, title, start, body_start) in enumerate(headings):
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        path = tuple(entry[1] for entry in stack)

        end = len(text)
        for later_level, _, later_start, _ in headings[index + 1 :]:
            if later_level <= level:
                end = later_start
                break

        sections.append(
            Section(
                title=title,
                level=level,
                path=path,
                start_offset=start,
                body_offset=body_start,
                end_offset=end,
            )
        )
    return sections


def find_section(text: str, name: str) -> Section:
    """Locate one section by title, by its full heading path, or by a path suffix.

    Suffix matching exists because the outermost heading is usually the note's own title,
    and nobody wants to type it to reach a nested section. The suffix is matched against
    whole path segments, so ``Relations > Detail`` cannot accidentally select a heading
    merely *called* ``Relations > Detail``.

    Ambiguity is an error: two sections called ``Notes`` are a real thing in a long note,
    and silently editing the first one would be an edit the caller never asked for.
    """
    sections = scan_sections(text)
    sought = name.strip().casefold()
    if not sought:
        raise SectionError("empty section name")

    by_path = [item for item in sections if item.path_label.casefold() == sought]
    if len(by_path) == 1:
        return by_path[0]
    if len(by_path) > 1:
        raise SectionError(f"section {name!r} is ambiguous; give its full heading path")

    segments = tuple(part.strip().casefold() for part in sought.split(">") if part.strip())
    if len(segments) > 1:
        by_suffix = [
            item
            for item in sections
            if tuple(part.casefold() for part in item.path[-len(segments) :]) == segments
        ]
        if len(by_suffix) == 1:
            return by_suffix[0]
        if len(by_suffix) > 1:
            paths = ", ".join(item.path_label for item in by_suffix)
            raise SectionError(f"section {name!r} is ambiguous: {paths}")

    by_title = [item for item in sections if item.title.casefold() == sought]
    if len(by_title) == 1:
        return by_title[0]
    if len(by_title) > 1:
        paths = ", ".join(item.path_label for item in by_title)
        raise SectionError(f"section {name!r} is ambiguous: {paths}")

    known = ", ".join(item.path_label for item in sections) or "(none)"
    raise SectionError(f"no section {name!r}; the note has: {known}")


def _block(content: str, *, trailing_blank: bool) -> str:
    """Normalize a body fragment to end with the separation a section needs."""
    stripped = content.strip("\n")
    if not stripped:
        return "\n" if trailing_blank else ""
    return stripped + ("\n\n" if trailing_blank else "\n")


def apply_edit(text: str, name: str, content: str, *, mode: str = "replace") -> str:
    """Splice a section body. The heading itself is never rewritten."""
    section = find_section(text, name)
    body = text[section.body_offset : section.end_offset]
    # A section that ends at end-of-file needs one trailing newline, not two.
    trailing_blank = section.end_offset != len(text)

    if mode == "replace":
        new_body = _block(content, trailing_blank=trailing_blank)
    elif mode == "append":
        existing = body.strip("\n")
        new_body = _block(
            f"{existing}\n\n{content.strip()}" if existing else content,
            trailing_blank=trailing_blank,
        )
    elif mode == "prepend":
        existing = body.strip("\n")
        new_body = _block(
            f"{content.strip()}\n\n{existing}" if existing else content,
            trailing_blank=trailing_blank,
        )
    else:
        raise SectionError(f"unknown edit mode {mode!r}; use replace, append, or prepend")

    return text[: section.body_offset] + new_body + text[section.end_offset :]
