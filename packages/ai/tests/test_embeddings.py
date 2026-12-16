"""Embed_texts: deterministic fake vectors, dim reporting, empty batch.

Plus the seam: a registered `tamtree.embedding_providers` implementation
takes the batch in-process, and everything else keeps the router path.
"""

import asyncio
from collections.abc import Sequence
from typing import Any, ClassVar

import pytest
import tamtree_ai.providers.embeddings as embeddings_module
from tamtree_ai.providers.embeddings import (
    EMBED_CONCURRENCY,
    EMBED_MAX_BATCH_TEXTS,
    EMBED_MAX_BATCH_TOKENS,
    FAKE_EMBED_DIMS,
    embed_texts,
    fake_embedding,
)
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.groups import GROUP_EMBEDDING_PROVIDERS

_FAKE_PROFILE: dict[str, Any] = {
    "id": "11111111-1111-1111-1111-111111111111",
    "name": "fake default",
    "provider": "fake",
    "model": "fakemodel",
    "params": {},
    "api_key": None,
    "is_default": True,
}


async def test_fake_profile_is_deterministic_and_offline() -> None:
    batch = await embed_texts(_FAKE_PROFILE, ["hello world", "goodbye world"])
    assert batch.dim == FAKE_EMBED_DIMS
    assert batch.vectors[0] == fake_embedding("hello world")
    assert batch.vectors[0] != batch.vectors[1]
    assert batch.provider == "fake"
    assert batch.tokens == 0


async def test_empty_batch() -> None:
    batch = await embed_texts(_FAKE_PROFILE, [])
    assert batch.vectors == []
    assert batch.dim == 0


# -- The in-process provider seam ----------------------------------------


class _LocalEmbedder:
    """Stands in for a bundled ONNX model — no endpoint for LiteLLM to call."""

    name: ClassVar[str] = "localonnx"
    dim: ClassVar[int] = 3
    calls: ClassVar[list[list[str]]] = []

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        _LocalEmbedder.calls.append(list(texts))
        return [[float(len(text)), 0.5, -0.5] for text in texts]


def _registry_with_local() -> PluginRegistry:
    registry = PluginRegistry()
    registry.register(GROUP_EMBEDDING_PROVIDERS, "localonnx", _LocalEmbedder(), plugin="p")
    return registry


async def test_a_registered_provider_takes_the_batch_in_process() -> None:
    _LocalEmbedder.calls.clear()
    profile = {**_FAKE_PROFILE, "provider": "localonnx", "model": "bge-small"}
    batch = await embed_texts(profile, ["alpha", "be"], registry=_registry_with_local())
    assert _LocalEmbedder.calls == [["alpha", "be"]]
    assert batch.dim == 3
    assert batch.vectors == [[5.0, 0.5, -0.5], [2.0, 0.5, -0.5]]
    assert batch.provider == "localonnx"
    assert batch.tokens == 0


async def test_a_profile_naming_no_registered_provider_keeps_the_existing_path() -> None:
    """BC-B: the 8-dim `fake` provider behaves identically with a registry in hand."""
    batch = await embed_texts(_FAKE_PROFILE, ["hello world"], registry=_registry_with_local())
    assert batch.dim == FAKE_EMBED_DIMS
    assert batch.vectors[0] == fake_embedding("hello world")


async def test_a_registered_provider_is_not_reached_without_a_registry() -> None:
    """Every existing caller passes no registry and must keep its v1 behaviour."""
    _LocalEmbedder.calls.clear()
    batch = await embed_texts(_FAKE_PROFILE, ["hello world"])
    assert _LocalEmbedder.calls == []
    assert batch.dim == FAKE_EMBED_DIMS


async def test_a_registered_provider_gets_an_empty_batch_right() -> None:
    _LocalEmbedder.calls.clear()
    profile = {**_FAKE_PROFILE, "provider": "localonnx", "model": "bge-small"}
    batch = await embed_texts(profile, [], registry=_registry_with_local())
    assert batch.vectors == []
    assert _LocalEmbedder.calls == []


# -- The router path slices into provider-sized requests --------------------
#
# Before this, every text went into one `aembedding` call with no slicing at all.
# For KB ingestion that meant a whole document per request — a few thousand
# chunks for a large manual, past OpenAI's ~2048-input and ~300 k-token caps — so
# the call was rejected on size however much time it was given, and one failure
# lost the whole document.

_ROUTER_PROFILE: dict[str, Any] = {**_FAKE_PROFILE, "provider": "openai", "model": "text-embed"}


class _FakeRouter:
    """Records each `aembedding` call and answers with well-formed rows."""

    def __init__(
        self,
        *,
        dim: int = 4,
        tokens_per_call: int = 7,
        shuffle: bool = False,
        dim_on_second_call: int | None = None,
        drop_one: bool = False,
    ) -> None:
        self.calls: list[list[str]] = []
        self._dim = dim
        self._tokens = tokens_per_call
        self._shuffle = shuffle
        self._dim_on_second = dim_on_second_call
        self._drop_one = drop_one

    async def aembedding(self, *, model: str, input: list[str]) -> Any:
        self.calls.append(list(input))
        dim = self._dim
        if self._dim_on_second is not None and len(self.calls) == 2:
            dim = self._dim_on_second
        rows: list[dict[str, Any]] = [
            {"index": position, "embedding": [float(len(text))] * dim}
            for position, text in enumerate(input)
        ]
        if self._drop_one and rows:
            rows.pop()
        if self._shuffle:
            rows.reverse()
        return type(
            "Response",
            (),
            {"data": rows, "usage": type("Usage", (), {"prompt_tokens": self._tokens})()},
        )()


@pytest.fixture
def router(monkeypatch: pytest.MonkeyPatch) -> _FakeRouter:
    fake = _FakeRouter()
    monkeypatch.setattr(embeddings_module, "build_router", lambda profiles: fake)
    return fake


def _install(monkeypatch: pytest.MonkeyPatch, fake: _FakeRouter) -> _FakeRouter:
    monkeypatch.setattr(embeddings_module, "build_router", lambda profiles: fake)
    return fake


async def test_one_text_is_still_one_call(router: _FakeRouter) -> None:
    """Every non-ingest caller passes a single text — a memory, a search query.

    The slicer must be invisible to them, or slicing would be a behaviour change for
    three call sites that never had this problem.
    """
    batch = await embed_texts(_ROUTER_PROFILE, ["just the one"])
    assert router.calls == [["just the one"]]
    assert len(batch.vectors) == 1
    assert batch.tokens == 7


async def test_a_document_is_sliced_by_input_count(router: _FakeRouter) -> None:
    texts = [f"chunk {index}" for index in range(EMBED_MAX_BATCH_TEXTS * 2 + 5)]
    batch = await embed_texts(_ROUTER_PROFILE, texts)

    assert len(router.calls) == 3, "two full slices and a remainder"
    assert [len(call) for call in router.calls] == [
        EMBED_MAX_BATCH_TEXTS,
        EMBED_MAX_BATCH_TEXTS,
        5,
    ]
    # Every text embedded exactly once, and the vectors come back aligned with
    # the texts that produced them — the fake encodes len(text) into the vector,
    # so a misalignment here is visible rather than merely suspected.
    assert len(batch.vectors) == len(texts)
    assert [vector[0] for vector in batch.vectors] == [float(len(text)) for text in texts]


async def test_a_document_is_sliced_by_token_estimate(monkeypatch: pytest.MonkeyPatch) -> None:
    """The count cap alone is not enough: 512 chunks of 800 tokens is 410 k
    tokens, comfortably past a 300 k per-request cap, in a single slice the
    count check would have waved through."""
    fake = _install(monkeypatch, _FakeRouter())
    # Sized so each text estimates at exactly a quarter of the token cap:
    # "word " is 5 chars per word, so chars/4 (1.25 per word) is the larger of
    # the two estimates and decides. Four then fit per slice — far below
    # EMBED_MAX_BATCH_TEXTS, which is the point.
    big = "word " * (EMBED_MAX_BATCH_TOKENS // 5)
    assert embeddings_module._estimate_tokens(big) == EMBED_MAX_BATCH_TOKENS // 4
    await embed_texts(_ROUTER_PROFILE, [big] * 9)

    assert [len(call) for call in fake.calls] == [4, 4, 1]


async def test_tokens_sum_across_slices(monkeypatch: pytest.MonkeyPatch) -> None:
    """The spend ledger bills this number.

    Read off the last response instead of summed, a document embedded in twelve
    requests reports one request's tokens and every large ingest is under-billed
    by an order of magnitude.
    """
    fake = _install(monkeypatch, _FakeRouter(tokens_per_call=11))
    batch = await embed_texts(_ROUTER_PROFILE, [f"c{i}" for i in range(EMBED_MAX_BATCH_TEXTS + 1)])
    assert len(fake.calls) == 2
    assert batch.tokens == 22, "11 per call across two calls, not 11"


async def test_the_heartbeat_beats_once_per_slice(monkeypatch: pytest.MonkeyPatch) -> None:
    """What actually keeps a long embed alive.

    A stage-boundary beat fires once, before the first request. A document in a
    dozen requests would then go the whole embed without another.
    """
    fake = _install(monkeypatch, _FakeRouter())
    beats = 0

    def beat() -> None:
        nonlocal beats
        beats += 1

    await embed_texts(
        _ROUTER_PROFILE, [f"c{i}" for i in range(EMBED_MAX_BATCH_TEXTS * 2)], heartbeat=beat
    )
    assert beats == len(fake.calls) == 2


async def test_slices_run_a_few_at_a_time_and_come_back_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A large document is many slices: they are embedded `EMBED_CONCURRENCY`
    at a time, and each vector still lands against its own text even when a
    later slice answers first."""
    in_flight = 0
    most = 0
    started = 0

    class _SlowFirst(_FakeRouter):
        async def aembedding(self, *, model: str, input: list[str]) -> Any:
            nonlocal in_flight, most, started
            started += 1
            in_flight += 1
            most = max(most, in_flight)
            # Earlier slices answer later, so slices finish out of order.
            await asyncio.sleep(0.01 * (10 - started))
            try:
                return await super().aembedding(model=model, input=input)
            finally:
                in_flight -= 1

    _install(monkeypatch, _SlowFirst())
    texts = [f"t{'x' * (i % 7)}" for i in range(EMBED_MAX_BATCH_TEXTS * 8)]

    batch = await embed_texts(_ROUTER_PROFILE, texts)

    assert [vector[0] for vector in batch.vectors] == [float(len(text)) for text in texts]
    assert most == EMBED_CONCURRENCY


async def test_vectors_are_ordered_by_the_providers_index(monkeypatch: pytest.MonkeyPatch) -> None:
    """A misordered response must not misalign chunk text against chunk vector.

    The single call this replaced could take `data` order on trust. A dozen calls
    zipped back against the original pieces cannot: every chunk would be stored
    with its neighbour's vector, and nothing downstream would notice — retrieval
    keeps working and the results are quietly wrong.
    """
    fake = _install(monkeypatch, _FakeRouter(shuffle=True))
    texts = ["a", "bb", "ccc"]
    batch = await embed_texts(_ROUTER_PROFILE, texts)
    assert len(fake.calls) == 1
    assert [vector[0] for vector in batch.vectors] == [1.0, 2.0, 3.0]


async def test_a_width_change_between_slices_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two widths in one document means two embedding spaces in one KB.

    `guard_embedding_drift` catches a model change *between* writes; nothing
    caught it *within* one, because before there was only ever one request.
    """
    _install(monkeypatch, _FakeRouter(dim=4, dim_on_second_call=8))
    with pytest.raises(RuntimeError, match="two embedding spaces"):
        await embed_texts(_ROUTER_PROFILE, [f"c{i}" for i in range(EMBED_MAX_BATCH_TEXTS + 1)])


async def test_a_short_response_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fewer vectors than texts would shift every later chunk's vector by one."""
    _install(monkeypatch, _FakeRouter(drop_one=True))
    with pytest.raises(RuntimeError, match="returned 2 vectors for 3 texts"):
        await embed_texts(_ROUTER_PROFILE, ["a", "b", "c"])
