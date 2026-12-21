"""Packing retrieved chunks into a context.

Pure functions, so the acceptance line "the packed context never exceeds the
budget" is checked over many shapes of input rather than one, along with the
other promises: a passage said once, a neighbour kept beside its own hit, and
the strongest hits at the edges when asked.
"""

import random

import pytest
from tamtree_plugin_sdk.retrieval import RetrievedChunk
from tamtree_server.agents.context_packing import (
    DEFAULT_CONTEXT_WINDOW,
    MIN_RESERVE_TOKENS,
    budget_for_window,
    pack,
)


def _words(text: str) -> int:
    return len(text.split())


def _chunk(chunk_id: str, text: str | None = None, *, context: bool = False) -> RetrievedChunk:
    return RetrievedChunk(
        id=chunk_id,
        document_id="d",
        document_title="D",
        ord=0,
        text=text if text is not None else f"distinct words for {chunk_id} here",
        score=0.0 if context else 1.0,
        is_context=context,
    )


def test_budget_leaves_room_for_the_rest_of_the_call() -> None:
    assert budget_for_window(128_000) == 96_000
    assert budget_for_window(4_000) == 4_000 - MIN_RESERVE_TOKENS
    assert budget_for_window(None) == budget_for_window(DEFAULT_CONTEXT_WINDOW)


@pytest.mark.parametrize("seed", range(25))
def test_the_packed_context_never_exceeds_the_budget(seed: int) -> None:
    rng = random.Random(seed)
    chunks = []
    for i in range(rng.randint(0, 30)):
        chunks.append(_chunk(f"h{i}", " ".join(f"w{i}x{j}" for j in range(rng.randint(1, 60)))))
        for j in range(rng.randint(0, 2)):
            chunks.append(_chunk(f"h{i}c{j}", f"ctx {i} {j} " * rng.randint(1, 20), context=True))
    budget = rng.randint(0, 400)
    result = pack(chunks, budget=budget, count=_words)
    assert sum(_words(c.text) for c in result.chunks) == result.tokens <= budget


def test_no_budget_keeps_everything_in_order() -> None:
    chunks = [_chunk("a"), _chunk("a1", context=True), _chunk("b")]
    assert pack(chunks, budget=None, count=_words).chunks == chunks


def test_a_passage_is_said_once_exact_or_nearly() -> None:
    policy = "refunds are issued within thirty days of purchase for every plan we sell"
    chunks = [
        _chunk("a", policy),
        _chunk("b", "  REFUNDS are issued within thirty days of purchase for every plan we sell "),
        _chunk("c", policy + " today"),
        _chunk("d", "shipping is free above fifty dollars on all orders"),
    ]
    result = pack(chunks, budget=None, count=_words)
    assert [c.id for c in result.chunks] == ["a", "d"]
    assert result.duplicates == 2


def test_a_hit_that_does_not_fit_is_skipped_and_its_context_with_it() -> None:
    chunks = [
        _chunk("big", "x " * 50),
        _chunk("big-ctx", "y " * 2, context=True),
        _chunk("small", "z z"),
    ]
    result = pack(chunks, budget=10, count=_words)
    assert [c.id for c in result.chunks] == ["small"]
    assert result.dropped == 2


def test_edges_puts_the_strongest_first_and_last() -> None:
    chunks = []
    for rank in range(1, 6):
        chunks += [_chunk(f"r{rank}"), _chunk(f"r{rank}-ctx", context=True)]
    result = pack(chunks, budget=None, count=_words, order="edges")
    hits = [c.id for c in result.chunks if not c.is_context]
    assert hits == ["r1", "r3", "r5", "r4", "r2"]
    ids = [c.id for c in result.chunks]
    assert all(ids[ids.index(h) + 1] == f"{h}-ctx" for h in hits)
