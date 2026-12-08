"""What a search asks for.

The vocabulary is deliberately the product's, not the tables': a caller asks for notes,
observations, and relations, and the layer below maps that onto row types.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from memory.temporal import TemporalFilter, TemporalQualifierError


class SearchItemType(StrEnum):
    NOTES = "notes"
    OBSERVATIONS = "observations"
    RELATIONS = "relations"

    @property
    def row_type(self) -> str:
        return {
            SearchItemType.NOTES: "entity",
            SearchItemType.OBSERVATIONS: "observation",
            SearchItemType.RELATIONS: "relation",
        }[self]


class SearchMode(StrEnum):
    """How relevance is decided.

    ``SEMANTIC`` and ``HYBRID`` rank *notes*, because a vector belongs to a passage and a
    passage belongs to a note. ``TEXT`` ranks whatever rows were asked for, including single
    observations and relations.
    """

    TEXT = "text"
    SEMANTIC = "semantic"
    HYBRID = "hybrid"


class QueryError(ValueError):
    """A query asked for things that cannot be answered together."""


def resolve_mode(mode: SearchMode, semantic_available: bool) -> SearchMode:
    """What will actually run.

    A caller who asked for semantic search without the extra installed gets keyword search
    rather than an error: the vault still answers, it just answers a smaller question.
    Callers that want to tell the user report this value.
    """
    if mode is SearchMode.TEXT:
        return SearchMode.TEXT
    return mode if semantic_available else SearchMode.TEXT


DEFAULT_ITEM_TYPES = (SearchItemType.NOTES,)
STATEMENT_ITEM_TYPES = (SearchItemType.OBSERVATIONS, SearchItemType.RELATIONS)

_RELATIVE = re.compile(r"^(\d+)\s*(m|min|h|hour|d|day|w|week)s?$", re.IGNORECASE)
_UNIT_SECONDS = {"m": 60, "min": 60, "h": 3600, "hour": 3600, "d": 86400,
                 "day": 86400, "w": 604800, "week": 604800}


def parse_since(text: str | None, *, now: datetime | None = None) -> str | None:
    """Turn ``7d`` / ``24h`` / ``last week`` / an ISO date into a canonical instant.

    Windows shorter than a day are widened to one day: a memory asked about "the last
    hour" is still a question about today, and truncating to the hour would drop notes
    written minutes ago for reasons the caller cannot see.
    """
    if text is None:
        return None
    value = text.strip().lower()
    if not value:
        return None

    reference = now or datetime.now(UTC)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=UTC)

    day = 86400
    seconds: int | None = None

    match = _RELATIVE.match(value)
    if match is not None:
        seconds = max(int(match.group(1)) * _UNIT_SECONDS[match.group(2).lower()], day)
    elif value == "today":
        seconds = day
    elif value == "yesterday":
        seconds = 2 * day
    elif value in {"last week", "past week"}:
        seconds = 7 * day
    elif value in {"last month", "past month"}:
        seconds = 30 * day
    else:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as error:
            raise TemporalQualifierError(
                f"cannot read since={text!r}; use 7d, 24h, 'last week', or a date"
            ) from error
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    moment = reference - timedelta(seconds=seconds or day)
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass(frozen=True, slots=True)
class SearchQuery:
    text: str | None = None
    # None means "unspecified", which is *not* the same as explicitly asking for notes:
    # only an unspecified scope may be widened to statements by a validity filter.
    item_types: tuple[SearchItemType, ...] | None = None
    note_types: tuple[str, ...] = field(default_factory=tuple)
    categories: tuple[str, ...] = field(default_factory=tuple)
    since: str | None = None
    temporal: TemporalFilter | None = None
    mode: SearchMode = SearchMode.TEXT
    limit: int = 10
    offset: int = 0
    # Which project's notes this query may see. None means "every project in the vault",
    # which is what a command-line search over the whole vault asks for; a single project
    # id is what a caller working inside one project asks for. A query never sees an edge
    # or a statement from a project it did not name -- the same closure the graph keeps.
    project_ids: tuple[int, ...] | None = None


@dataclass(frozen=True, slots=True)
class SearchHit:
    row_type: str
    ref_id: int
    entity_id: int
    title: str | None
    permalink: str | None
    file_path: str
    snippet: str | None
    score: float | None
    metadata: dict


def effective_item_types(query: SearchQuery) -> tuple[SearchItemType, ...]:
    """What a query actually searches, once its own filters are taken into account.

    A validity-time question is a question about *statements*, not about notes: a note
    carries no interval, only the observations and relations inside it do. Asking "was
    this true on July 28" against note rows would therefore always answer "no".

    So when a temporal filter is present and the caller left the item types
    unspecified, the query resolves to observations and relations. An explicit choice is
    always honored -- someone who asked for notes gets notes, empty as that may be.
    """
    if query.item_types is not None:
        return query.item_types
    if query.temporal is not None:
        return STATEMENT_ITEM_TYPES
    return DEFAULT_ITEM_TYPES
