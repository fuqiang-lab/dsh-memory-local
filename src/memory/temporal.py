"""Authored validity time.

A note may say *when* a statement holds, not just that it holds. The qualifier is
written inline, in front of an observation or relation, using the same Markdown the rest
of the note already uses:

    - [decision] @effective[2026-06-10,2026-07-27) 缓存层使用 Redis
    - [decision] @effective:2026-07-27 缓存层使用 Memcached
    - [due] @:2026-08-01 完成迁移

Two axes exist and are never converted into one another:

* ``DATE``    -- calendar days, ``2026-07-27``
* ``INSTANT`` -- moments, ``2026-07-27T00:00:00.000000Z``

Converting a date to an instant would invent a time of day and a timezone the author
never wrote, so the conversion is deliberately absent. A range whose bounds disagree
about the axis is an error, not a guess.

Every bound is canonicalized to a fixed-width lexeme, which is what lets a plain text
comparison in SQL be a chronological comparison.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from memory.timefmt import DATE_FORMAT, format_instant


class TemporalQualifierError(ValueError):
    """A qualifier, range literal, or bound failed to parse or validate."""


class TimeKind(StrEnum):
    """Which kind of time a statement is about.

    ``recorded`` is deliberately absent: when the system learned something is not
    something an author writes down.
    """

    EFFECTIVE = "effective"
    VALID = "valid"
    OCCURRED = "occurred"
    DUE = "due"
    MENTIONED = "mentioned"


DEFAULT_TIME_KIND = TimeKind.VALID


class TemporalRangeAxis(StrEnum):
    DATE = "date"
    INSTANT = "instant"


# A date bound is exactly the canonical form, so authored and stored text agree. The
# anchored pattern also rejects the compact `20260610` shape that date.fromisoformat
# accepts on 3.11+, which would break fixed-width ordering.
_DATE_BOUND = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_INSTANT_BOUND = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}")

_RANGE_LITERAL = re.compile(
    r"^(?P<open>[\[(])(?P<lower>[^,\[\]()]*),(?P<upper>[^,\[\]()]*)(?P<close>[\])])$"
)

# `@`, then an optional kind, then either a range literal, a quoted phrase, or a bare
# point. A kind must be followed by `:` or by the value itself, which is what keeps
# `@todo` and `someone@example.com` from being read as qualifiers.
_QUALIFIER = re.compile(
    r"^@(?:(?P<kind>[a-z]+)(?::|(?=[\[(\"])))?"
    r'(?P<value>[\[(][^\[\]()]*,[^\[\]()]*[\])]|"[^"]*"|\d\S*)'
    r"(?=\s|$)"
)


@dataclass(frozen=True, slots=True)
class TemporalWindow:
    """A half-open-ish interval on one axis.

    ``lower``/``upper`` of ``None`` mean unbounded on that side. Both bounds are
    canonical lexemes; comparison between them is therefore a string comparison.
    """

    axis: TemporalRangeAxis
    lower: str | None
    upper: str | None
    lower_inclusive: bool = True
    upper_inclusive: bool = False
    is_empty: bool = False


@dataclass(frozen=True, slots=True)
class TemporalAssertion:
    time_kind: TimeKind
    window: TemporalWindow
    source_text: str


@dataclass(frozen=True, slots=True)
class TemporalFilter:
    kind: TimeKind | None
    window: TemporalWindow | None


def _canonical_bound(text: str) -> tuple[TemporalRangeAxis, str]:
    """Canonicalize one bound and report which axis it belongs to."""
    value = text.strip()
    if not value:
        raise TemporalQualifierError("empty bound")
    if _DATE_BOUND.match(value):
        try:
            parsed_date = date.fromisoformat(value)
        except ValueError as error:
            raise TemporalQualifierError(f"invalid date bound {value!r}") from error
        return TemporalRangeAxis.DATE, parsed_date.strftime(DATE_FORMAT)
    if _INSTANT_BOUND.match(value):
        normalized = value.replace("Z", "+00:00").replace("z", "+00:00")
        try:
            parsed_instant = datetime.fromisoformat(normalized)
        except ValueError as error:
            raise TemporalQualifierError(f"invalid instant bound {value!r}") from error
        return TemporalRangeAxis.INSTANT, format_instant(parsed_instant)
    raise TemporalQualifierError(
        f"unparseable bound {value!r}; write YYYY-MM-DD or an ISO instant"
    )


def _resolve_bounds(
    lower_text: str, upper_text: str
) -> tuple[TemporalRangeAxis, str | None, str | None]:
    """Canonicalize both bounds, enforcing that they share one axis."""
    axes: set[TemporalRangeAxis] = set()
    lower = upper = None
    if lower_text.strip():
        axis, lower = _canonical_bound(lower_text)
        axes.add(axis)
    if upper_text.strip():
        axis, upper = _canonical_bound(upper_text)
        axes.add(axis)
    if not axes:
        raise TemporalQualifierError("a range needs at least one bound")
    if len(axes) > 1:
        raise TemporalQualifierError(
            "range mixes a date bound with an instant bound; they are different axes"
        )
    return axes.pop(), lower, upper


def _emptiness(
    lower: str | None, upper: str | None, lower_inclusive: bool, upper_inclusive: bool
) -> bool:
    """A range is empty when it delimits no point at all."""
    if lower is None or upper is None:
        return False
    if lower > upper:
        return True
    if lower == upper:
        # A single point survives only when both ends claim it.
        return not (lower_inclusive and upper_inclusive)
    return False


def parse_range_literal(text: str) -> TemporalWindow:
    """Parse ``[a,b)`` / ``(a,b]`` / ``[,b)`` into a window."""
    match = _RANGE_LITERAL.match(text.strip())
    if match is None:
        raise TemporalQualifierError(f"not a range literal: {text!r}")
    axis, lower, upper = _resolve_bounds(match.group("lower"), match.group("upper"))
    lower_inclusive = match.group("open") == "["
    upper_inclusive = match.group("close") == "]"
    return TemporalWindow(
        axis=axis,
        lower=lower,
        upper=upper,
        lower_inclusive=lower_inclusive,
        upper_inclusive=upper_inclusive,
        is_empty=_emptiness(lower, upper, lower_inclusive, upper_inclusive),
    )


def point_window(text: str, *, onward: bool) -> TemporalWindow:
    """Parse one bound.

    ``onward=True`` is the authored meaning of a bare point: ``@2026-07-27`` states
    ``[2026-07-27,)`` -- true from that day forward. ``onward=False`` is the meaning of a
    *query* point: ``valid_at=2026-07-28`` asks about that day alone, the degenerate
    closed range ``[p,p]``.
    """
    axis, canonical = _canonical_bound(text)
    if onward:
        return TemporalWindow(
            axis=axis, lower=canonical, upper=None, lower_inclusive=True
        )
    return TemporalWindow(
        axis=axis,
        lower=canonical,
        upper=canonical,
        lower_inclusive=True,
        upper_inclusive=True,
    )


def find_qualifier(text: str) -> tuple[str, str] | None:
    """Split a leading ``@...`` qualifier from the rest of the line, without judging it.

    Finding and reading are separate on purpose. The caller decides what to do with a
    token that *looks* like a qualifier and then fails to read -- keeping the author's text
    is the safe answer, and it needs to know where the token ended without paying for a
    parse that raised. Returns ``(qualifier, remainder)``, or None when the line has no
    ``@``-prefixed qualifier at all.
    """
    stripped = text.strip()
    match = _QUALIFIER.match(stripped)
    if match is None:
        return None
    return match.group(0), stripped[match.end() :].lstrip()


def parse_qualifier(text: str) -> TemporalAssertion:
    """Parse a leading ``@...`` qualifier into an assertion."""
    match = _QUALIFIER.match(text.strip())
    if match is None:
        raise TemporalQualifierError(f"not a temporal qualifier: {text!r}")

    raw_kind = match.group("kind")
    if raw_kind is None:
        time_kind = DEFAULT_TIME_KIND
    else:
        try:
            time_kind = TimeKind(raw_kind)
        except ValueError as error:
            allowed = ", ".join(kind.value for kind in TimeKind)
            raise TemporalQualifierError(
                f"unknown time kind {raw_kind!r}; expected one of {allowed}"
            ) from error

    value = match.group("value")
    if value.startswith('"'):
        # Deliberate: natural-language dates need a parser this project does not ship,
        # and guessing "June 2026" into a range would be worse than refusing it.
        raise TemporalQualifierError(
            f"natural-language bound {value} is not supported yet; write an ISO date"
        )
    if value.startswith("[") or value.startswith("("):
        window = parse_range_literal(value)
    else:
        window = point_window(value, onward=True)

    return TemporalAssertion(
        time_kind=time_kind, window=window, source_text=match.group(0)
    )


def parse_temporal_filter(
    *,
    valid_at: str | None = None,
    valid_overlaps: str | None = None,
    time_kind: str | None = None,
) -> TemporalFilter | None:
    """Build a query filter.

    ``valid_at`` and ``valid_overlaps`` are two ways to ask the same overlap question, so
    giving both is refused rather than silently preferring one.
    """
    if valid_at is not None and valid_overlaps is not None:
        raise TemporalQualifierError(
            "give valid_at or valid_overlaps, not both; they ask the same question"
        )

    kind = None
    if time_kind is not None:
        try:
            kind = TimeKind(time_kind)
        except ValueError as error:
            allowed = ", ".join(item.value for item in TimeKind)
            raise TemporalQualifierError(
                f"unknown time_kind {time_kind!r}; expected one of {allowed}"
            ) from error

    window = None
    if valid_at is not None:
        window = point_window(valid_at, onward=False)
    elif valid_overlaps is not None:
        window = parse_range_literal(valid_overlaps)

    if kind is None and window is None:
        return None
    return TemporalFilter(kind=kind, window=window)
