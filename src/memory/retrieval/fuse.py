"""Fuse several rankings into one.

Reciprocal rank fusion, deliberately, rather than adding normalised scores.

Keyword relevance (bm25, lower is better) and vector similarity (cosine, bounded and
higher-better) live on incomparable scales. Adding them requires normalising each one,
choosing a weight per leg, and re-choosing both whenever the corpus changes shape. RRF
reads only *rank*, so it needs no normalisation, exposes no weight to tune, and cannot be
silently corrupted by one leg's scores drifting in scale.

The cost is that RRF throws away how much better rank 1 was than rank 2. For finding notes
in a personal vault that trade is worth making: the ordering is stable and explicable,
which matters more than squeezing out a fractionally better position.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Hashable, Sequence

# The usual RRF damping constant. It is not a tuning knob so much as a scale for "how much
# a low rank still counts"; changing it changes how eagerly the legs are trusted equally.
DEFAULT_RRF_K = 60


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[Hashable]], *, k: int = DEFAULT_RRF_K
) -> list[tuple[Hashable, float]]:
    """Fuse ranked key lists into one ranked list of ``(key, score)``.

    Ties break on the key's string form, so the output order is deterministic and a test
    can assert an exact sequence rather than "one of these two orders".
    """
    scores: dict[Hashable, float] = defaultdict(float)
    for ranking in rankings:
        for rank, key in enumerate(ranking, start=1):
            scores[key] += 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], str(item[0])))


def dedupe(keys: Sequence[Hashable]) -> list[Hashable]:
    """Keep first occurrences, so a leg that repeats a key cannot double-count it."""
    seen: set[Hashable] = set()
    kept: list[Hashable] = []
    for key in keys:
        if key in seen:
            continue
        seen.add(key)
        kept.append(key)
    return kept
