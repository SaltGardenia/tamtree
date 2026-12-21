"""Drafting a starter golden set from a knowledge base.

The sampler spreads over documents and stops reading early; the drafter turns
each passage into a question with a retrieval check expecting that passage. The
endpoint is exercised against the in-memory store with a scripted model.
"""

from collections.abc import AsyncIterator

from tamtree_plugin_sdk.vectorstore import Chunk
from tamtree_server.evals.golden_set import draft_cases, sample_chunks

LONG = "Refunds are paid within thirty days of purchase for every plan we sell to customers."


def _chunk(doc: str, n: int, text: str = LONG) -> Chunk:
    return Chunk(id=f"{doc}-{n}", document_id=doc, ord=n, text=text, embedding=None)


async def _stream(chunks: list[Chunk], read: list[int]) -> AsyncIterator[Chunk]:
    for chunk in chunks:
        read.append(1)
        yield chunk


async def test_samples_spread_over_documents_and_skip_slivers() -> None:
    corpus = [_chunk("a", i) for i in range(5)] + [_chunk("b", 0), _chunk("c", 0, "tiny")]
    picked = await sample_chunks(_stream(corpus, []), 3)
    assert [c.id for c in picked] == ["a-0", "b-0", "a-1"]


async def test_sampling_stops_reading_once_it_has_enough_to_choose_from() -> None:
    read: list[int] = []
    corpus = [_chunk("a", i) for i in range(500)]
    await sample_chunks(_stream(corpus, read), 2)
    assert len(read) == 16  # count x 8 candidates, not the whole corpus


async def test_each_draft_asks_for_the_passage_it_came_from() -> None:
    asked: list[str] = []

    async def ask(passage: str, system: str) -> str:
        asked.append(passage)
        return "" if passage.startswith("skip") else '"How long do refunds take?"\nextra'

    cases = await draft_cases([_chunk("a", 0), _chunk("b", 0, "skip " + LONG)], ask, k=3)
    assert len(asked) == 2
    (case,) = cases
    assert case["input"] == "How long do refunds take?"
    assert case["assertions"] == [
        {
            "type": "retrieval_recall_at_k",
            "expected_chunks": ["a-0"],
            "expected_documents": [],
            "k": 3,
        }
    ]
