"""Canonical fixed-width timestamps.

Every timestamp stored in the index is a fixed-width UTC lexeme, so a plain text
comparison is a chronological comparison. Nothing downstream has to parse a date to
order or range-filter rows, and the SQLite and future backends cannot disagree about
how a bound sorts.

Two shapes exist because the design treats calendar dates and instants as separate
axes that are never converted into one another:

* a date bound   -> ``2026-07-27``
* an instant     -> ``2026-07-27T00:00:00.000000Z``

Converting a date to an instant would invent a time of day (and a timezone) the author
never wrote, so the conversion is deliberately absent.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

DATE_FORMAT = "%Y-%m-%d"
INSTANT_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def to_canonical(value: datetime | date | str) -> str:
    """Render a value as its canonical lexeme.

    A ``date`` keeps the date axis. A ``datetime`` keeps the instant axis. Naive
    datetimes are read as UTC rather than rejected, because a note carrying
    ``created: 2026-07-27`` has no offset to lose.
    """
    if isinstance(value, datetime):
        return format_instant(value)
    if isinstance(value, date):
        return value.strftime(DATE_FORMAT)
    return normalize_bound(value)


def format_instant(value: datetime) -> str:
    """Render an instant as the fixed-width UTC lexeme."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime(INSTANT_FORMAT)


def normalize_bound(value: str) -> str:
    """Normalize one authored bound into its canonical lexeme.

    Kept intentionally small in M1: the full bound grammar (ranges, quoted dates,
    relative phrases) arrives with the temporal projection in M2.
    """
    text = value.strip()
    if not text:
        raise ValueError("empty timestamp bound")
    # A date-only bound keeps the date axis.
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return date.fromisoformat(text).strftime(DATE_FORMAT)
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return format_instant(parsed)


def now_canonical() -> str:
    """The current instant as a canonical lexeme."""
    return format_instant(datetime.now(UTC))
