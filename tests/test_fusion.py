"""Chunking and rank fusion.

Neither depends on an embedding model or a vector extension, so both are tested directly
rather than through a chain that would make a failure hard to localise.
"""

from __future__ import annotations

import pytest

from memory.retrieval.chunking import chunk_body
from memory.retrieval.fuse import dedupe, reciprocal_rank_fusion


def texts(chunks) -> list[str]:
    return [chunk.text for chunk in chunks]


def test_paragraphs_become_chunks():
    body = "First paragraph.\n\nSecond paragraph.\n\nThird paragraph."
    chunks = chunk_body(body)
    assert len(chunks) >= 1
    assert "First paragraph." in chunks[0].text


def test_a_heading_stays_with_the_body_beneath_it():
    body = "## Observations\n- [fact] one\n- [fact] two"
    chunks = chunk_body(body)
    assert chunks[0].text.startswith("## Observations")
    assert "one" in chunks[0].text


def test_a_heading_separates_chunks_that_would_otherwise_merge():
    body = "## A\n" + ("x" * 50) + "\n\n## B\n" + ("y" * 50)
    chunks = chunk_body(body)
    assert any(chunk.text.startswith("## A") for chunk in chunks)
    assert any(chunk.text.startswith("## B") for chunk in chunks)


def test_small_blocks_merge_forward():
    body = "\n\n".join(["one", "two", "three", "four"])
    chunks = chunk_body(body, max_chars=40, min_chars=5)
    assert len(chunks) < 4, "tiny blocks should not each become their own chunk"


def test_an_oversized_block_is_split():
    body = "\n".join(f"line {index} " + "z" * 40 for index in range(20))
    chunks = chunk_body(body, max_chars=100)
    assert len(chunks) > 1
    assert all(len(chunk.text) <= 140 for chunk in chunks)


def test_ordinals_are_sequential():
    body = "\n\n".join("p" * 200 for _ in range(4))
    chunks = chunk_body(body, max_chars=250)
    assert [chunk.ord for chunk in chunks] == list(range(len(chunks)))


def test_an_empty_body_has_no_chunks():
    assert chunk_body("") == []
    assert chunk_body("   \n\n  ") == []


def test_a_short_note_still_produces_one_chunk():
    chunks = chunk_body("tiny")
    assert len(chunks) == 1
    assert chunks[0].text == "tiny"


def test_a_fenced_example_does_not_start_a_section():
    body = "## Real\ntext\n\n```\n## Not A Heading\n```\n"
    chunks = chunk_body(body)
    assert len(chunks) == 1


# --- fusion ---------------------------------------------------------------------


def test_a_key_in_both_rankings_beats_one_in_either():
    fused = reciprocal_rank_fusion([["b", "a"], ["a", "c"]])
    assert fused[0][0] == "a", "agreement between legs must win"


def test_rank_order_within_a_single_leg_is_preserved():
    fused = reciprocal_rank_fusion([["first", "second", "third"]])
    assert [key for key, _ in fused] == ["first", "second", "third"]


def test_scores_decrease_with_rank():
    fused = reciprocal_rank_fusion([["a", "b", "c"]])
    scores = [score for _, score in fused]
    assert scores == sorted(scores, reverse=True)


def test_an_empty_leg_does_not_change_the_other():
    assert reciprocal_rank_fusion([["a", "b"], []]) == reciprocal_rank_fusion([["a", "b"]])


def test_no_rankings_yields_nothing():
    assert reciprocal_rank_fusion([]) == []


def test_ties_break_deterministically():
    # Same position in different legs, so the scores are identical.
    first = reciprocal_rank_fusion([["a"], ["b"]])
    second = reciprocal_rank_fusion([["b"], ["a"]])
    assert first == second, "tie order must not depend on argument order"


def test_dedupe_keeps_first_occurrence():
    assert dedupe(["a", "b", "a", "c", "b"]) == ["a", "b", "c"]


def test_dedupe_prevents_a_leg_from_double_counting():
    fused = dict(reciprocal_rank_fusion([dedupe(["a", "a", "b"]), ["b"]]))
    plain = dict(reciprocal_rank_fusion([["a", "b"], ["b"]]))
    assert fused["a"] == pytest.approx(plain["a"])
