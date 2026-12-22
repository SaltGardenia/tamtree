"""Embedding helper shared by the Embed node and KB ingestion.

`embed_texts` is the single place that turns text into vectors via a resolved
`model_profiles` row — the fake profile stays deterministic and offline,
a registered `tamtree.embedding_providers` implementation runs in-process,
and everything else goes through the LiteLLM Router. KB ingestion calls it behind
the engine's `Ingestor` seam so the engine never imports the AI stack.
"""

import asyncio
import hashlib
import math
import struct
from collections.abc import Callable
from typing import Any

from tamtree_kernel import PluginRegistry

from tamtree_ai.providers.model_types import FAKE_PROVIDER, ModelProfile, build_router, translating

__all__ = [
    "EMBED_MAX_BATCH_TEXTS",
    "EMBED_MAX_BATCH_TOKENS",
    "FAKE_EMBED_DIMS",
    "EmbeddingBatch",
    "embed_texts",
    "fake_embedding",
]

FAKE_EMBED_DIMS = 8

#: How many texts may go into one provider request, and how many estimated
#: tokens. Either cap can bite first — a KB of one-line records hits the count
#: long before the tokens, a KB of 800-token chunks hits the tokens with only a
#: few hundred texts — so the slicer applies both.
#:
#: Deliberately below OpenAI's documented ~2048 inputs and ~300 k tokens per
#: request rather than at them: the token figure here is an estimate (see
#: `_estimate_tokens`), and a slice that is 20 % too large is a failed ingest
#: while one that is 20 % too small is one extra HTTP round trip.
#:
#: A conservative shared default rather than per-provider values. A local ONNX
#: provider has entirely different limits, but it also never reaches this
#: code — `registry.embedding_providers()` short-circuits above — so a per-
#: provider table would today have exactly one row. It becomes worth having when
#: a second router-backed provider actually needs different numbers.
EMBED_MAX_BATCH_TEXTS = 512
EMBED_MAX_BATCH_TOKENS = 100_000
# Slices of one call embedded at once. Conservative, to stay inside a
# provider's per-key rate limit while hiding most of the per-request latency.
EMBED_CONCURRENCY = 4


def fake_embedding(text: str) -> list[float]:
    """Determinism: a stable pseudo-embedding from the text alone, so
    fake-profile runs are reproducible with zero network."""
    digest = hashlib.sha256(text.encode()).digest()
    ints = struct.unpack(f">{FAKE_EMBED_DIMS}I", digest)
    return [round(value / 0xFFFFFFFF * 2 - 1, 6) for value in ints]


def _estimate_tokens(text: str) -> int:
    """Estimated tokens, `max(words, chars/4)`.

    The same heuristic as `tamtree_nodes.knowledge.chunking.count_tokens`, reimplemented
    rather than imported: **import-linter Rule 4 forbids `tamtree_ai` from
    importing `tamtree_nodes`**, and this is sizing a provider request, which is
    `packages/ai`'s own business. Do not "fix" the duplication by adding the
    import — the contract will fail.

    Taking the max of both estimates keeps it conservative for prose (word-
    dominated) and for dense or CJK text (character-dominated), where counting
    words alone badly underestimates. An estimate is adequate here for the same
    reason it is there: it sizes a batch, it does not bill anyone. Real token
    counts come back from the provider and are what `EmbeddingBatch.tokens`
    carries.
    """
    if not text:
        return 0
    return max(len(text.split()), math.ceil(len(text) / 4))


def _slice_batches(texts: list[str], *, max_texts: int, max_tokens: int) -> list[tuple[int, int]]:
    """`texts` split into `[start, end)` spans, each within both caps.

    Returned as index spans rather than lists of text so the caller can zip the
    results back against the original order without holding a second copy of a
    document's worth of strings.

    A single text over `max_tokens` gets its own span rather than an error: the
    provider is the authority on its own limits, and refusing a chunk here would
    fail an ingest that might well have succeeded. It is also nearly impossible
    in practice — chunks are cut to `chunk_target_tokens`, which is three orders
    of magnitude below this cap.
    """
    spans: list[tuple[int, int]] = []
    start = 0
    tokens = 0
    for index, text in enumerate(texts):
        cost = _estimate_tokens(text)
        # `index > start` guards the oversized-single-text case: without it a
        # text bigger than the cap would close an empty span forever.
        if index > start and (index - start >= max_texts or tokens + cost > max_tokens):
            spans.append((start, index))
            start = index
            tokens = 0
        tokens += cost
    if start < len(texts):
        spans.append((start, len(texts)))
    return spans


class EmbeddingBatch:
    """Result of embedding a batch: the vectors plus the usage attribution the
    caller ledgers."""

    __slots__ = ("dim", "model", "provider", "tokens", "vectors")

    def __init__(
        self,
        vectors: list[list[float]],
        *,
        provider: str,
        model: str,
        tokens: int,
    ) -> None:
        self.vectors = vectors
        self.dim = len(vectors[0]) if vectors else 0
        self.provider = provider
        self.model = model
        self.tokens = tokens


async def embed_texts(
    profile_data: dict[str, Any],
    texts: list[str],
    *,
    registry: PluginRegistry | None = None,
    heartbeat: Callable[[], None] | None = None,
    timeout: float | None = None,
    num_retries: int | None = None,
) -> EmbeddingBatch:
    """Embed `texts` with a resolved `model_profiles` row (the dict shape the
    engine's `ModelResolver.resolve_profile` returns, credential decrypted).

    `registry` is the seam: when the profile's `provider` names a registered
    `tamtree.embedding_providers` implementation, the batch is embedded
    **in-process** by that provider — the one case a LiteLLM route cannot express
    (a bundled ONNX model, a local runtime). Everything else takes the router path
    unchanged, and a caller with no registry to hand keeps the v1 behaviour
    exactly (BC-A). Reached as a parameter rather than an import: `packages/ai`
    resolves extension families only through the registry (Rule 4).

    **The router path slices.** It used to pass every text in one
    `aembedding` call with no slicing by count or tokens at all, which for KB
    ingestion meant a whole document in one request — a few thousand chunks for a
    large manual, past OpenAI's ~2048-input and ~300 k-token caps, so the call
    was rejected on size no matter how much time it was given. It was also
    all-or-nothing: one failure lost the document.

    Batching lives here rather than at the `ChunkWriter` call site because this
    is the function that owns the provider's limits, and both callers have the
    same problem. Every other caller passes a single text (a memory, a search
    query), so for them the slicer produces exactly one span and nothing changes.

    `heartbeat` is the ingest activity's, beaten once per slice. Stage-boundary
    beats cannot carry this step: embedding a whole document is one stage, and
    it is the one that most reliably exceeds the 90 s heartbeat window.
    """
    profile = ModelProfile.model_validate(profile_data)
    provider = None if registry is None else registry.embedding_providers().get(profile.provider)
    if provider is not None:
        vectors = [] if not texts else [list(vector) for vector in await provider.embed(texts)]
        return EmbeddingBatch(
            vectors,
            provider=profile.provider,
            model=profile.model,
            # In-process embedding buys no tokens from anyone; a fabricated count
            # would put a cost against a call that never left the worker.
            tokens=0,
        )
    if not texts:
        return EmbeddingBatch([], provider=profile.provider, model=profile.model, tokens=0)
    if profile.provider == FAKE_PROVIDER:
        return EmbeddingBatch(
            [fake_embedding(text) for text in texts],
            provider=profile.provider,
            model=profile.model,
            tokens=0,
        )
    router = build_router([profile])
    # Only the retrieval path sets these — a query
    # embedding runs inside a per-stage budget that owns its own retries.
    # Ingest leaves both unset and keeps LiteLLM's behaviour exactly.
    limits: dict[str, Any] = {}
    if timeout is not None:
        limits["timeout"] = timeout
    if num_retries is not None:
        limits["num_retries"] = num_retries
    # Up to `EMBED_CONCURRENCY` slices in flight at once: a large document is
    # dozens of slices, and awaiting them one by one made ingest time the
    # provider's latency times the slice count.
    gate = asyncio.Semaphore(EMBED_CONCURRENCY)

    async def embed_slice(start: int, end: int) -> tuple[list[list[float]], int]:
        window = texts[start:end]
        async with gate:
            with translating(profile.name, profile.provider):
                response = await router.aembedding(model=profile.name, input=window, **limits)
        if heartbeat is not None:
            heartbeat()
        # Ordered by the provider's own `index` where it gives one. The single
        # call this replaced could take `data` order on trust; a dozen calls
        # zipped back against the original pieces cannot, and a silent
        # misalignment stores every chunk's text against its neighbour's vector.
        rows = sorted(response.data, key=lambda row: row.get("index", 0))
        if len(rows) != len(window):
            raise RuntimeError(
                f"embedding provider returned {len(rows)} vectors for {len(window)} texts"
            )
        usage = getattr(response, "usage", None)
        used = int(getattr(usage, "prompt_tokens", 0) or 0) if usage is not None else 0
        return [[float(value) for value in row["embedding"]] for row in rows], used

    # A TaskGroup, not `gather`: when one slice fails, the others are
    # cancelled rather than left running (and billing) behind the error. The
    # caller sees that error itself, not the group wrapping it.
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [
                group.create_task(embed_slice(start, end))
                for start, end in _slice_batches(
                    texts, max_texts=EMBED_MAX_BATCH_TEXTS, max_tokens=EMBED_MAX_BATCH_TOKENS
                )
            ]
    except ExceptionGroup as failed:
        raise failed.exceptions[0] from None
    vectors = []
    # Summed across slices, not read off the last response. The spend
    # ledger (`ChunkWriter.ledger_embedding`) bills this number, so a document
    # embedded in twelve requests must report all twelve or the cost of every
    # large ingest is under-reported by an order of magnitude.
    tokens = 0
    # Asserted consistent across slices rather than taken from the first. Two
    # widths in one document would mean two embedding spaces in one KB, which
    # retrieval cannot detect — it keeps returning results and the results are
    # noise. `guard_embedding_drift` guards the model *between* writes; this is
    # the same failure *within* one. Slices are reassembled in their order.
    dim = -1
    for task in tasks:
        slice_vectors, used = task.result()
        tokens += used
        for vector in slice_vectors:
            if dim < 0:
                dim = len(vector)
            elif len(vector) != dim:
                raise RuntimeError(
                    f"embedding provider returned {len(vector)}-dim and {dim}-dim vectors"
                    " in one document; a knowledge base cannot hold two embedding spaces"
                )
            vectors.append(vector)
    return EmbeddingBatch(vectors, provider=profile.provider, model=profile.model, tokens=tokens)
