"""Draft a starter golden set from a knowledge base.

A retrieval eval needs questions whose right answers are known. The cheapest
honest start is to take passages the knowledge base holds and ask a model to
write the question each one answers: the passage is then, by construction, what
a good search for that question should find. The drafts are a starting point —
a person keeps, edits or drops each one before it gates anything.

Sampling is spread across documents (round-robin over them, in the store's own
order) so a starter set covers the corpus rather than the first file, and it
reads the chunks through `ChunkIterable` (Tamtree keeps no copy), stopping
as soon as it has enough to choose from.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from tamtree_plugin_sdk.vectorstore import Chunk

__all__ = ["MAX_GOLDEN_CASES", "draft_cases", "sample_chunks"]

MAX_GOLDEN_CASES = 50
#: Read at most this many chunks per wanted case before choosing: enough to
#: spread over documents, bounded so a large corpus is not read whole.
_CANDIDATES_PER_CASE = 8
#: A passage too short to have a question in it.
_MIN_CHARS = 80
_PASSAGE_CHARS = 1500

_SYSTEM = (
    "Write one question a person might ask that this passage answers. Use the"
    " person's words, not the passage's, and do not mention the passage."
    " Reply with the question only, on one line."
)


async def sample_chunks(chunks: AsyncIterator[Chunk], count: int) -> list[Chunk]:
    """Up to `count` substantial chunks, spread round-robin over documents."""
    by_document: dict[str, list[Chunk]] = {}
    read = 0
    async for chunk in chunks:
        read += 1
        if len(chunk.text.strip()) >= _MIN_CHARS:
            by_document.setdefault(chunk.document_id, []).append(chunk)
        if read >= count * _CANDIDATES_PER_CASE:
            break
    picked: list[Chunk] = []
    queues = [list(group) for group in by_document.values()]
    while len(picked) < count and any(queues):
        for queue in queues:
            if queue and len(picked) < count:
                picked.append(queue.pop(0))
    return picked


async def draft_cases(
    samples: list[Chunk],
    ask: Callable[[str, str], Awaitable[str]],
    *,
    k: int = 5,
) -> list[dict[str, Any]]:
    """One draft eval case per sampled chunk: the question it answers, and a
    retrieval check expecting that chunk in the top `k`. A chunk the model
    could not write a question for is skipped rather than guessed at."""
    cases: list[dict[str, Any]] = []
    for chunk in samples:
        reply = await ask(chunk.text[:_PASSAGE_CHARS], _SYSTEM)
        question = next((line.strip() for line in reply.splitlines() if line.strip()), "")
        question = question.strip("\"'").strip()
        if not question:
            continue
        cases.append(
            {
                "name": question[:120],
                "input": question,
                "assertions": [
                    {
                        "type": "retrieval_recall_at_k",
                        "expected_chunks": [chunk.id],
                        "expected_documents": [],
                        "k": k,
                    }
                ],
                "source_document_id": chunk.document_id,
            }
        )
    return cases
