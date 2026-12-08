"""Parse a Markdown note into its structured model.

Pure string -> data. No database, no vault access, and never a rewrite of the source
bytes. Keeping the projection replayable from files, and the parser testable without
fixtures on disk, is what makes Markdown the source of truth rather than a copy of it.

**Block structure comes from a Markdown parser, not from a line pattern.** Whether a line
is an observation depends on what surrounds it: the same `- [cat] x` is a fact in a list, a
code sample under a fence or four spaces of indent, and callout chrome inside a blockquote.
No line-shaped regex can tell those apart, and the attempts to approximate it minted
observations out of indented code and turn `- [>]`/`- [/]` task markers into categories.
markdown-it supplies the nesting, and this module supplies the grammar.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

import yaml
from markdown_it import MarkdownIt

from memory.temporal import TemporalQualifierError, find_qualifier, parse_qualifier
from memory.timefmt import format_instant, to_canonical

DEFAULT_NOTE_TYPE = "note"

# --- Line grammars ---------------------------------------------------------------
#
# The grammars below read one *prose block* at a time: the raw source of a paragraph or
# list item, with its Markdown block markers already removed. `- [decision] use Redis`
# arrives as `[decision] use Redis`, so nothing here has to know how a list is spelled.

_OBSERVATION = re.compile(r"^\[(?P<category>[^\[\]()]+)\]\s*(?P<rest>.*)$")

# `- [text](url)` is a Markdown link, not an observation.
_MARKDOWN_LINK_HEAD = re.compile(r"^\[[^\]]*\]\(")

# `type [[Target]] (context)` with an optional quoted multi-word type. The tail is
# captured whole rather than as a parenthesized group, because a context may itself
# contain parentheses and only a balanced scan can find where it starts.
_RELATION = re.compile(
    r"^(?:"
    r'"(?P<quoted_double>[^"]+)"'
    r"|'(?P<quoted_single>[^']+)'"
    r"|(?P<word>[^\s\[\]()]+)"
    r")\s+\[\[(?P<target>[^\]|]+)(?:\|[^\]]*)?\]\](?P<tail>.*)$"
)

# `[[Target]] (context)` alone is an implicit `links_to`.
_RELATION_BARE = re.compile(r"^\[\[(?P<target>[^\]|]+)(?:\|[^\]]*)?\]\](?P<tail>.*)$")

# A clock value shares the bracket shape of a category, so an indexed transcript would
# mint one junk observation per spoken line. Timecodes stay ordinary content.
_TIMESTAMP_CATEGORY = re.compile(r"^\d{1,3}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?$")

_INLINE_CODE_RUN = re.compile(r"`+")

# Inline tags. The lookahead rejects `#bm:links_to`-style directives and any tag that
# runs into a word character, so a heading (`# Title`) never matches either.
_TAG = re.compile(r"(?<![\w#])#([A-Za-z0-9_\-/]+)(?![\w:])")

_WHITESPACE = re.compile(r"\s+")


def slugify(value: str) -> str:
    """Derive a permalink slug, preserving non-ASCII letters.

    ASCII casefolds so `Cache Layer` and `cache layer` agree, while a title written in
    another script keeps its characters instead of collapsing to dashes.
    """
    pieces: list[str] = []
    for char in value.strip().casefold():
        if char.isalnum():
            pieces.append(char)
        elif pieces and pieces[-1] != "-":
            pieces.append("-")
    return "".join(pieces).strip("-")


# --- Model -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ParsedObservation:
    category: str
    content: str
    context: str | None
    tags: tuple[str, ...]
    time_qualifier: str | None
    line: int


@dataclass(frozen=True, slots=True)
class ParsedRelation:
    relation_type: str
    to_name: str
    context: str | None
    time_qualifier: str | None
    line: int


@dataclass(frozen=True, slots=True)
class ParsedNote:
    file_path: str
    title: str
    note_type: str
    permalink: str
    # True when the author wrote `permalink:` in frontmatter. The projection uses this
    # to separate an explicit rename (honor it) from a derived slug (never recompute).
    permalink_explicit: bool
    tags: tuple[str, ...]
    metadata: dict[str, Any]
    created_at: str
    updated_at: str
    observations: tuple[ParsedObservation, ...] = field(default_factory=tuple)
    relations: tuple[ParsedRelation, ...] = field(default_factory=tuple)
    body: str = ""
    # Reasons a line was not projected as authored. They never fail the note: a note is
    # still knowledge when one of its lines is unusable, and the line keeps the exact text
    # the author wrote either way.
    warnings: tuple[str, ...] = field(default_factory=tuple)


# --- Frontmatter -----------------------------------------------------------------


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split leading YAML frontmatter from the body.

    The body is returned byte-for-byte as given; nothing here normalizes YAML. A
    document with an unterminated fence is treated as having no frontmatter rather than
    raising, so a half-written note still indexes.
    """
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines(keepends=True)
    if lines[0].strip() != "---":
        return {}, text
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            raw = "".join(lines[1:index])
            body = "".join(lines[index + 1 :])
            loaded = yaml.safe_load(raw) if raw.strip() else None
            if loaded is None:
                return {}, body
            if not isinstance(loaded, dict):
                raise ValueError("frontmatter must be a mapping")
            return loaded, body
    return {}, text


def _stringify_frontmatter(value: Any) -> Any:
    """Render frontmatter scalars as strings for the JSON metadata column."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (date, datetime)):
        return to_canonical(value)
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return [_stringify_frontmatter(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _stringify_frontmatter(item) for key, item in value.items()}
    return str(value)


def _tags_from_frontmatter(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return tuple(tag.strip() for tag in value.split(",") if tag.strip())
    if isinstance(value, list):
        return tuple(str(tag).strip() for tag in value if str(tag).strip())
    return ()


STANDARD_KEYS = frozenset(
    {"title", "type", "tags", "permalink", "created", "modified", "schema"}
)


# --- Block structure -------------------------------------------------------------

_MD = MarkdownIt()

# The only block type whose source the grammars read. Fences, indented code, HTML blocks
# and headings produce other token types, so a code sample can never be mistaken for a
# fact -- which is the whole reason this module parses Markdown instead of lines.
_PROSE_BLOCK = "inline"


@dataclass(frozen=True, slots=True)
class _Block:
    """One prose block, with the nesting context its grammar depends on.

    ``text`` is the block's raw source with its Markdown block markers removed, and
    ``line`` is where it starts in the note (1-based), which is what a warning has to name.
    """

    text: str
    line: int
    in_bullet_item: bool
    in_blockquote: bool


def _fold_lines(text: str) -> str:
    """Collapse Markdown soft line breaks into single spaces.

    A fact wrapped over two source lines is one fact, and the newline is presentation. The
    words are preserved; only the break is folded, so nothing the author wrote is lost.
    """
    return " ".join(part.strip() for part in text.splitlines() if part.strip())


def _blocks(body: str) -> list[_Block]:
    """Every prose block in document order, with its nesting context."""
    blocks: list[_Block] = []
    bullet_depth = 0
    item_depth = 0
    blockquote_depth = 0
    for token in _MD.parse(body):
        kind = token.type
        if kind == "blockquote_open":
            blockquote_depth += 1
        elif kind == "blockquote_close":
            blockquote_depth -= 1
        elif kind == "bullet_list_open":
            bullet_depth += 1
        elif kind == "bullet_list_close":
            bullet_depth -= 1
        elif kind == "list_item_open":
            item_depth += 1
        elif kind == "list_item_close":
            item_depth -= 1
        elif kind == _PROSE_BLOCK:
            blocks.append(
                _Block(
                    text=token.content,
                    line=(token.map[0] + 1) if token.map else 1,
                    # Bullet lists and ordered lists are distinguished on purpose: an
                    # enumeration (`1. [decision] x`) is not this vault's observation
                    # syntax, and widening the grammar to it would be a behaviour change
                    # nobody asked for.
                    in_bullet_item=bullet_depth > 0 and item_depth > 0,
                    in_blockquote=blockquote_depth > 0,
                )
            )
    return blocks


# --- Inline scanning -------------------------------------------------------------


def _code_span_ranges(text: str) -> list[tuple[int, int]]:
    """Source ranges occupied by inline code spans, by CommonMark's delimiter rule.

    A `[[link]]` written inside backticks is prose *about* a link, so it must not become
    one. The spans are located here rather than read off the token stream because the
    tokens have already dropped the backticks that delimit them, and a range is what
    masking needs.
    """
    runs = [(match.start(), match.end()) for match in _INLINE_CODE_RUN.finditer(text)]
    ranges: list[tuple[int, int]] = []
    index = 0
    while index < len(runs):
        start, end = runs[index]
        width = end - start
        for following in range(index + 1, len(runs)):
            later_start, later_end = runs[following]
            if later_end - later_start == width:
                ranges.append((start, later_end))
                index = following
                break
        index += 1
    return ranges


def _masked(text: str, ranges: list[tuple[int, int]]) -> str:
    """Blank the given ranges, preserving length so offsets still address the original."""
    if not ranges:
        return text
    characters = list(text)
    for start, end in ranges:
        for position in range(start, end):
            characters[position] = " "
    return "".join(characters)


def _is_escaped(text: str, position: int) -> bool:
    """Whether the character at ``position`` is escaped by an odd run of backslashes."""
    slash_count = 0
    position -= 1
    while position >= 0 and text[position] == "\\":
        slash_count += 1
        position -= 1
    return slash_count % 2 == 1


def _wikilink_targets(text: str) -> list[str]:
    """Every wiki-link target in one block, skipping code spans and escaped brackets.

    Nested brackets are matched by depth, so `[[Outer [[Inner]]]]` names one target rather
    than leaving a truncated one behind. An alias (`[[Target|display]]`) is display text,
    not part of the address.
    """
    masked = _masked(text, _code_span_ranges(text))
    targets: list[str] = []
    position = 0
    while True:
        start = masked.find("[[", position)
        if start == -1:
            break
        if _is_escaped(masked, start):
            position = start + 2
            continue
        depth = 1
        cursor = start + 2
        end = -1
        while cursor < len(masked) - 1:
            pair = masked[cursor : cursor + 2]
            if pair == "[[" and not _is_escaped(masked, cursor):
                depth += 1
                cursor += 2
            elif pair == "]]" and not _is_escaped(masked, cursor):
                depth -= 1
                if depth == 0:
                    end = cursor
                    break
                cursor += 2
            else:
                cursor += 1
        if end == -1:
            break
        target = _clean_target(masked[start + 2 : end].split("|", 1)[0])
        if target:
            targets.append(target)
        position = end + 2
    return targets


# `[text](destination "title")` and its reference form `[text][label]`. The destination may
# be wrapped in angle brackets, which is how a path containing spaces is escaped.
_INLINE_LINK = re.compile(
    r"(?<!!)"  # a leading `!` makes it an image, which names a picture, not a note
    r"\[(?P<text>[^\]\[]*)\]"
    r"\((?P<destination><[^>]*>|[^)\s]*)(?:\s+[\"'][^\"']*[\"'])?\)"
)
_REFERENCE_LINK = re.compile(r"(?<!!)\[(?P<text>[^\]\[]*)\]\[(?P<label>[^\]\[]*)\]")
_REFERENCE_DEFINITION = re.compile(
    # The destination is either an angle-bracketed value, which may contain spaces, or a
    # bare path that runs to the end of the line, because `Getting Started.md` contains
    # one. A quoted title may follow either form.
    r"^[ ]{0,3}\[(?P<label>[^\]\[]+)\]:[ \t]*"
    r"(?P<destination><[^>]*>|[^\s]+(?:[ \t]+[^\s]+)*?)"
    r"(?:[ \t]+[\"'][^\"']*[\"'])?[ \t]*$",
    re.MULTILINE,
)
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def _link_destination(raw: str) -> str | None:
    """The note path a Markdown link names, or None when it names no note.

    Fragments and query strings do not change which file a link targets, so both are
    dropped. A destination that carries a URL scheme addresses something outside this
    vault (`https:`, `mailto:`, a `file:` path), and a fragment-only link points inside
    the current page; neither is an edge.
    """
    destination = raw.strip()
    if destination.startswith("<") and destination.endswith(">"):
        destination = destination[1:-1].strip()
    if not destination or destination.startswith("#"):
        return None
    if _SCHEME.match(destination):
        return None
    destination = destination.split("#", 1)[0].split("?", 1)[0]
    if not destination:
        return None
    return _clean_target(destination) or None


def _reference_definitions(text: str) -> dict[str, str]:
    """Every ``[label]: destination`` definition in a document, keyed by folded label."""
    return {
        match.group("label").strip().casefold(): match.group("destination")
        for match in _REFERENCE_DEFINITION.finditer(text)
    }


def _markdown_link_targets(
    text: str, definitions: dict[str, str] | None = None
) -> list[str]:
    """Every note path named by a Markdown link in one block.

    These are exact paths, not titles: the author wrote a file, so the graph stores the
    file. Nothing here adds an `.md`, guesses a title, or applies an alias -- resolution
    turns the path into a project path relative to the note, and a path that names no file
    stays unresolved until one appears, exactly like a wiki-link to a note not yet written.

    Inline code spans are masked first, so a link written inside backticks stays prose
    about a link. ``definitions`` is passed in because a reference-style link's target is
    defined anywhere in the document, not necessarily in the block that uses it.
    """
    masked = _masked(text, _code_span_ranges(text))
    targets: list[str] = []

    for match in _INLINE_LINK.finditer(masked):
        target = _link_destination(match.group("destination"))
        if target:
            targets.append(target)

    resolved = _reference_definitions(text) if definitions is None else definitions
    for match in _REFERENCE_LINK.finditer(masked):
        label = (match.group("label") or match.group("text")).strip().casefold()
        destination = resolved.get(label)
        if destination is None:
            continue
        target = _link_destination(destination)
        if target:
            targets.append(target)

    return targets


# --- Observation / relation grammar ----------------------------------------------


@dataclass(frozen=True, slots=True)
class _ObservationLine:
    """One parsed observation line, plus why it went unqualified if it did."""

    observation: ParsedObservation
    warning: str | None


def _split_qualifier(text: str, line: int) -> tuple[str | None, str, str | None]:
    """Peel a leading temporal qualifier off the line, but only when it reads as time.

    A token that looks like a qualifier and then fails to read is *not* peeled. Removing
    it would delete the author's text from its only copy -- the observation content -- and
    the derived interval would be missing anyway, so the trade is a silent loss in
    exchange for nothing. Instead the line keeps exactly what was written, stays full-text
    searchable, and the reason is reported.
    """
    found = find_qualifier(text)
    if found is None:
        return None, text, None
    candidate, remainder = found
    try:
        parse_qualifier(candidate)
    except TemporalQualifierError as error:
        return (
            None,
            text,
            f"line {line}: temporal qualifier {candidate!r} not applied "
            f"({error}); the text stays in the content",
        )
    return candidate, remainder, None


def _split_context(text: str) -> tuple[str, str | None]:
    """Split a trailing balanced ``(...)`` group off a line.

    Balanced rather than "from the last `(` to the final `)`", because a context may quote
    parentheses of its own: `(see (a) note)` is one context, not a truncated one.
    """
    trimmed = text.rstrip()
    if not trimmed.endswith(")"):
        return trimmed, None
    depth = 0
    for position in range(len(trimmed) - 1, -1, -1):
        character = trimmed[position]
        if character == ")":
            depth += 1
        elif character == "(":
            depth -= 1
            if depth == 0:
                context = trimmed[position + 1 : -1].strip()
                return trimmed[:position].rstrip(), (context or None)
    return trimmed, None


def _is_task_marker(category: str) -> bool:
    """Recognize the GFM/Obsidian task-marker family by the bracket shape it shares.

    `[ ]`, `[x]`, and `[-]` are the documented markers; `[>]`, `[/]`, and `[?]` belong to
    the same extended vocabulary and would otherwise become one-character categories.
    A single alphanumeric category other than x/X still parses as a category.
    """
    if len(category) != 1:
        return False
    return category in {"x", "X"} or not category.isalnum()


def _parse_observation(text: str, line: int) -> _ObservationLine | None:
    """Read one block as an observation, or report that it is not one."""
    if _MARKDOWN_LINK_HEAD.match(text):
        return None
    match = _OBSERVATION.match(text)
    if match is None:
        return None
    # The marker test runs on the raw bracket text: `[ ]` is a checkbox, and stripping it
    # to the empty string first would have turned it into a category-shaped nothing.
    raw_category = match.group("category")
    if _is_task_marker(raw_category) or _TIMESTAMP_CATEGORY.match(raw_category.strip()):
        return None
    category = raw_category.strip()
    if not category:
        return None

    qualifier, remainder, warning = _split_qualifier(match.group("rest"), line)
    remainder, context = _split_context(remainder)
    # Inline tags stay in the content. The tag list is a second, queryable projection of
    # the same words, not a replacement for them: a note read back must return what the
    # author wrote, and a tag the reader cannot see is a tag they cannot correct.
    tags = tuple(dict.fromkeys(_TAG.findall(remainder)))
    content = remainder.strip()
    if not content:
        return None
    return _ObservationLine(
        observation=ParsedObservation(
            category=category,
            content=content,
            context=context,
            tags=tags,
            time_qualifier=qualifier,
            line=line,
        ),
        warning=warning,
    )


def _tails_as_context(tail: str) -> tuple[bool, str | None]:
    """Read what follows a relation's target: nothing, one context, or a prose tail.

    An explicit relation line ends at its target or at its `(context)`. Anything else means
    the line is a sentence that happens to contain a wiki-link, and it must fall through to
    ordinary link handling so every link on it still becomes an edge.
    """
    remainder, context = _split_context(tail)
    if remainder.strip():
        return False, None
    return True, context


def _parse_relation(text: str, line: int) -> ParsedRelation | None:
    """Read one block as an explicit relation, or report that it is not one."""
    bare = _RELATION_BARE.match(text)
    if bare is not None:
        is_relation, context = _tails_as_context(bare.group("tail"))
        target = _clean_target(bare.group("target"))
        if is_relation and target:
            return ParsedRelation(
                relation_type="links_to",
                to_name=target,
                context=context,
                time_qualifier=None,
                line=line,
            )
        return None

    explicit = _RELATION.match(text)
    if explicit is None:
        return None
    is_relation, context = _tails_as_context(explicit.group("tail"))
    if not is_relation:
        return None
    relation_type = (
        explicit.group("quoted_double")
        or explicit.group("quoted_single")
        or explicit.group("word")
        or ""
    ).strip()
    target = _clean_target(explicit.group("target"))
    if not relation_type or not target:
        return None
    return ParsedRelation(
        relation_type=relation_type,
        to_name=target,
        context=context,
        time_qualifier=None,
        line=line,
    )


def _clean_target(value: str) -> str:
    return _WHITESPACE.sub(" ", value).strip()


def parse_note(
    text: str,
    *,
    file_path: str,
    fallback_created_at: str,
    fallback_updated_at: str,
    default_type: str = DEFAULT_NOTE_TYPE,
) -> ParsedNote:
    """Parse one note.

    ``fallback_*`` are the physical file timestamps used when the note carries no
    canonical ``created`` / ``modified``. They fall back independently: a note with only
    ``created`` still takes its ``updated_at`` from the file.
    """
    frontmatter, body = split_frontmatter(text)

    stem = file_path.rsplit("/", 1)[-1]
    if stem.endswith(".md"):
        stem = stem[: -len(".md")]
    title = str(frontmatter.get("title") or stem).strip() or stem
    note_type = str(frontmatter.get("type") or default_type).strip() or default_type
    explicit_permalink = str(frontmatter.get("permalink") or "").strip()
    permalink = explicit_permalink or slugify(title)

    created_at = (
        to_canonical(frontmatter["created"])
        if frontmatter.get("created") is not None
        else fallback_created_at
    )
    updated_at = (
        to_canonical(frontmatter["modified"])
        if frontmatter.get("modified") is not None
        else fallback_updated_at
    )

    metadata = {
        str(key): _stringify_frontmatter(value)
        for key, value in frontmatter.items()
        if key not in STANDARD_KEYS
    }

    observations: list[ParsedObservation] = []
    relations: list[ParsedRelation] = []
    warnings: list[str] = []

    # A reference-style link's target is defined once, anywhere in the document, and read
    # from whichever block uses it. Collecting the definitions up front keeps a link in one
    # paragraph resolvable by a definition in another.
    definitions = _reference_definitions(body)

    for block in _blocks(body):
        text = _fold_lines(block.text)
        if not text:
            continue

        # A block that reads as an explicit relation is that relation and nothing else:
        # scanning it again for wiki-links would file its own target a second time as
        # `links_to`. Everything else -- observations, prose, headings -- is scanned, which
        # is what makes `see [[X]]` inside an observation produce an edge.
        relation = _parse_relation(text, block.line) if block.in_bullet_item else None
        if relation is not None:
            relations.append(relation)
            continue

        # Observations inside a blockquote are callout chrome (`> [!info] Title`), not this
        # vault's observation syntax. Relations are still read there, because a quoted
        # `> - depends_on [[X]]` says what it says.
        if block.in_bullet_item and not block.in_blockquote:
            parsed = _parse_observation(text, block.line)
            if parsed is not None:
                if parsed.warning:
                    warnings.append(parsed.warning)
                observations.append(parsed.observation)

        for target in _wikilink_targets(text):
            relations.append(
                ParsedRelation(
                    relation_type="links_to",
                    to_name=target,
                    context=None,
                    time_qualifier=None,
                    line=block.line,
                )
            )

        for target in _markdown_link_targets(text, definitions):
            relations.append(
                ParsedRelation(
                    relation_type="links_to",
                    to_name=target,
                    context=None,
                    time_qualifier=None,
                    line=block.line,
                )
            )

    return ParsedNote(
        file_path=file_path,
        title=title,
        note_type=note_type,
        permalink=permalink,
        permalink_explicit=bool(explicit_permalink),
        tags=_tags_from_frontmatter(frontmatter.get("tags")),
        metadata=metadata,
        created_at=created_at,
        updated_at=updated_at,
        observations=tuple(observations),
        relations=dedupe_relations(relations),
        body=body,
        warnings=tuple(warnings),
    )


def dedupe_relations(relations: list[ParsedRelation]) -> tuple[ParsedRelation, ...]:
    """Collapse relations repeating the same type and target.

    Two prose mentions of the same note are one edge, not two. The first occurrence
    wins so the recorded context and line stay stable across re-parses.
    """
    seen: set[tuple[str, str]] = set()
    kept: list[ParsedRelation] = []
    for relation in relations:
        key = (relation.relation_type, relation.to_name.casefold())
        if key in seen:
            continue
        seen.add(key)
        kept.append(relation)
    return tuple(kept)


def parse_file_timestamps(mtime: float, ctime: float | None = None) -> tuple[str, str]:
    """Derive the fallback ``(created, updated)`` from physical file stats."""
    created = datetime.fromtimestamp(ctime if ctime is not None else mtime, tz=UTC)
    updated = datetime.fromtimestamp(mtime, tz=UTC)
    return format_instant(created), format_instant(updated)
