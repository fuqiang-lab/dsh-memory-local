"""Archive failures, kept distinguishable by what the caller should do next.

Two kinds of failure matter here and they are not the same: a document that needs creating
(a conflict-free first write) and a document that moved on (re-read, retry). Collapsing them
would make the caller reload and retry blindly, which is exactly how a consolidation pass
ends up clobbering a note someone edited by hand.
"""

from __future__ import annotations


class ArchiveError(Exception):
    """Base class for archive failures."""


class SegmentError(ArchiveError, ValueError):
    """The requested session segment could not be addressed."""


class ArchiveConflict(ArchiveError):
    """The document changed since the caller read it."""

    def __init__(self, message: str, *, expected: str | None, actual: str | None) -> None:
        super().__init__(message)
        self.expected = expected
        self.actual = actual


class PendingError(ArchiveError):
    """A pending turn could not be recorded or read back."""
