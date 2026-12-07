"""UTF-8 on every stream that is not a console.

Two entrypoints talk text over pipes -- the `mem` CLI and the plugin's JSON bridge -- and
both were wrong on Windows, in both directions, for the same reason: Python applies the
locale codec to a redirected stream.

* Output was written as `cp936`/`gbk`, so a body of plain Chinese became bytes a UTF-8
  reader shows as mojibake, and a body holding an emoji raised `UnicodeEncodeError`,
  killing the whole document.
* Input was *decoded* as `cp936` with `surrogateescape`, so unreadable bytes were not
  rejected. They arrived as lone surrogates, passed every check in between, and only
  failed inside the write path at `encode("utf-8")` -- with a message about surrogates
  and no hint about the pipe that sent them.

This lives in one module because the trap is easy to half-fix: setting the encoding while
leaving `errors` alone changes the table and nothing else, because `surrogateescape` is
what turns invalid bytes into text that looks fine until it is encoded again.

A console keeps its own codec, so interactive output on a legacy code page is unchanged.
Streams without `reconfigure` (pytest's capture, `None`, already-closed buffers) are left
alone rather than raising.
"""

from __future__ import annotations

import sys
from typing import Any


def _redirected(stream: Any) -> bool:
    """True when the stream is a pipe or file rather than a console."""
    try:
        return stream is not None and not stream.isatty()
    except (AttributeError, ValueError):
        return False


def _reconfigure(stream: Any, *, strict: bool) -> None:
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is None:
        return
    if strict:
        reconfigure(encoding="utf-8", errors="strict")
    else:
        reconfigure(encoding="utf-8")


def utf8_when_redirected() -> None:
    """Speak UTF-8 on stdin, stdout, and stderr whenever they are not a console.

    Call this before the first read: reconfiguring a stream that has already been read
    from raises, and a body decoded with the wrong codec cannot be recovered afterwards.
    """
    for stream in (sys.stdout, sys.stderr):
        if _redirected(stream):
            _reconfigure(stream, strict=False)

    # Input needs `errors="strict"` explicitly: the inherited handler is not `strict`, and
    # inheriting it is what let unreadable bytes travel as surrogates.
    if _redirected(sys.stdin):
        _reconfigure(sys.stdin, strict=True)
