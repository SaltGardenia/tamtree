"""The three knowledge nodes on the canvas.

Exercised over the in-memory `FakeRetriever` / `FakeIndexer` (`ctx.knowledge()`
and `ctx.indexing()`). What is under test is the *node*: how it resolves its
params, what shape it emits, and how it fails. Ranking quality is not — that is
proved against real stores in the conformance and retrieval-quality suites, and
duplicating it here with a substring matcher would only pin the fake's
behaviour. Neither is embedding, chunking or the drift guard, which are the
service's and are tested against a real database in
`packages/server/tests/test_knowledge_indexing.py`.
"""

from typing import Any

import pytest
from tamtree_nodes import KnowledgeChunkNode, KnowledgeSearchNode, KnowledgeUpsertNode
from tamtree_plugin_sdk import IndexItem, Item, NodeConfigurationError
from tamtree_plugin_sdk.testing import NodeContract
from tamtree_plugin_sdk.testing.fakes import FakeExecutionContext, FakeIndexer, FakeRetriever

WS = "ws_test"
KB = "kb_handbook"

_CORPUS = [
    "Refunds are issued within 30 days of purchase.",
    "Shipping is free above fifty dollars.",
    "Support answers refunds questions on weekdays.",
]


def _ctx(
    *, params: dict[str, Any] | None = None, items: list[Item] | None = None, seeded: bool = True
) -> tuple[FakeExecutionContext, FakeRetriever]:
    retriever = FakeRetriever()
    if seeded:
        retriever.seed(WS, KB, _CORPUS)
    base: dict[str, Any] = {"kb_id": KB, "query": "refunds"}
    ctx = FakeExecutionContext(
        workspace_id=WS,
        inputs={"main": items if items is not None else []},
        params=base | (params or {}),
        retriever=retriever,
    )
    return ctx, retriever


async def _run(**kwargs: Any) -> tuple[list[Item], FakeRetriever]:
    ctx, retriever = _ctx(**kwargs)
    outputs = await KnowledgeSearchNode().execute(ctx)
    return outputs["main"], retriever


class TestKnowledgeSearchNodeContract(NodeContract):
    def make_node(self) -> KnowledgeSearchNode:
        return KnowledgeSearchNode()

    def make_context(self) -> FakeExecutionContext:
        # The base contract's context has no retriever and no params, and this
        # node needs both to reach its output ports at all — `knowledge()`
        # raising on an unconfigured runtime is deliberate (see the test below).
        ctx, _ = _ctx(items=[Item.model_validate({"json": {"a": 1}})])
        return ctx


async def test_returns_one_item_per_match_by_default() -> None:
    items, _ = await _run()
    assert len(items) == 2  # both refunds chunks, not the shipping one
    first = items[0].json_
    assert set(first) >= {"text", "score", "metadata", "document_id", "kb_id", "query"}
    assert "refunds" in first["text"].lower()
    assert first["kb_id"] == KB
    assert first["query"] == "refunds"


async def test_every_item_carries_metadata_in_both_output_shapes() -> None:
    """Metadata rides on the node's output the way it does on the agent
    tool's, so a pipeline can filter or branch on where a chunk came from
    without a second lookup. Asserted on *every* item rather than the first,
    because a shape that carries it only sometimes is one a downstream Filter
    node cannot be written against.
    """
    per_item, _ = await _run()
    assert all("metadata" in item.json_ for item in per_item)

    single, _ = await _run(params={"output": "single"})
    assert all("metadata" in chunk for chunk in single[0].json_["chunks"])


async def test_single_output_keeps_matches_together() -> None:
    """What a prompt wants: one item carrying every chunk, rather than N items
    each carrying one, which would fan out into N prompts."""
    items, _ = await _run(params={"output": "single"})
    assert len(items) == 1
    payload = items[0].json_
    assert payload["query"] == "refunds"
    assert payload["kb_id"] == KB
    assert len(payload["chunks"]) == 2
    assert payload["chunk_ids"] == [chunk["chunk_id"] for chunk in payload["chunks"]]


async def test_both_shapes_carry_the_config_that_was_used() -> None:
    """A pipeline that records *how* it searched is debuggable; one that records
    only what it found is not."""
    per_item, _ = await _run()
    single, _ = await _run(params={"output": "single"})
    for payload in (per_item[0].json_, single[0].json_):
        assert set(payload["used"]) == {
            "mode",
            "k",
            "alpha",
            "distance_metric",
            "embed_profile",
            "vector_store",
            "neighbor_radius",
        }


async def test_searches_once_per_input_item() -> None:
    """The query is normally an expression over the item, so a batch of
    questions is a batch of searches — a node that searched only for the first
    item would silently drop the rest."""
    ctx = FakeExecutionContext(
        workspace_id=WS,
        inputs={"main": [Item.model_validate({"json": {"n": 1}}) for _ in range(3)]},
        params={"kb_id": KB, "query": "refunds", "output": "single"},
        retriever=(retriever := FakeRetriever()),
    )
    retriever.seed(WS, KB, _CORPUS)
    outputs = await KnowledgeSearchNode().execute(ctx)
    assert len(retriever.calls) == 3
    assert len(outputs["main"]) == 3


async def test_runs_with_no_input_item() -> None:
    """An editor test-run of a lone node has no upstream item; the node still
    runs so a literal query can be tried before a flow is wired."""
    items, retriever = await _run(items=[])
    assert len(retriever.calls) == 1
    assert items


async def test_tuning_params_reach_the_retriever() -> None:
    _, retriever = await _run(
        params={
            "mode": "dense",
            "top_k": 3,
            "alpha": 0.8,
            "min_score": 0.2,
            "filters": {"lang": "en"},
        }
    )
    call = retriever.calls[0]
    assert call["mode"] == "dense"
    assert call["k"] == 3
    assert call["alpha"] == pytest.approx(0.8)
    assert call["threshold"] == pytest.approx(0.2)
    assert call["filters"] == {"lang": "en"}


@pytest.mark.parametrize("mode", ["kb_default", "", None])
async def test_kb_default_mode_sends_no_mode(mode: object) -> None:
    """`kb_default` is the node's way of saying "don't override" — it must reach
    the service as absent, not as the literal string, or the service would try
    to dispatch a mode that does not exist."""
    _, retriever = await _run(params={"mode": mode})
    assert retriever.calls[0]["mode"] is None


@pytest.mark.parametrize(("top_k", "expected"), [(0, None), ("", None), (500, 50), (-4, 1)])
async def test_top_k_sentinel_and_clamp(top_k: object, expected: int | None) -> None:
    """0 means "use the KB's setting" because a cleared number box reads as 0;
    out-of-range values clamp rather than fail, since an author who typed 500
    wants as many as possible and a failed run teaches them nothing."""
    _, retriever = await _run(params={"top_k": top_k})
    assert retriever.calls[0]["k"] == expected


@pytest.mark.parametrize("filters", ['{"lang": "en"}', '{"lang":"en"}  '])
async def test_json_filters_accept_a_typed_string(filters: str) -> None:
    _, retriever = await _run(params={"filters": filters})
    assert retriever.calls[0]["filters"] == {"lang": "en"}


async def test_unusable_filters_are_dropped_not_fatal() -> None:
    """The KB's own filters still apply, so the search stays correctly scoped —
    failing the run over a malformed optional filter would be worse."""
    values: list[object] = ["not json", "", "[1,2]", None, {}]
    for value in values:
        _, retriever = await _run(params={"filters": value})
        assert retriever.calls[0]["filters"] is None


async def test_missing_kb_id_is_a_clear_error() -> None:
    ctx, _ = _ctx(params={"kb_id": ""})
    with pytest.raises(ValueError, match="Choose a knowledge base"):
        await KnowledgeSearchNode().execute(ctx)


async def test_empty_query_names_the_likely_cause() -> None:
    """Almost always an expression that resolved to nothing, so the message says
    so rather than only reporting the symptom."""
    ctx, _ = _ctx(params={"query": "  "})
    with pytest.raises(ValueError, match="expression resolves"):
        await KnowledgeSearchNode().execute(ctx)


async def test_unknown_kb_surfaces_as_a_node_error_not_data() -> None:
    """A foreign or deleted `kb_id` must fail loudly. The service does not
    distinguish "deleted" from "another workspace's", so neither does
    this message."""
    ctx, _ = _ctx(seeded=False)
    with pytest.raises(ValueError, match="was not found in this workspace"):
        await KnowledgeSearchNode().execute(ctx)


async def test_configuration_failures_are_not_retried_but_data_ones_are() -> None:
    """The line between the two, asserted rather than described.

    An unset knowledge base and a deleted one are `NodeConfigurationError`, so
    the engine fails the step non-retryably and the author sees the message
    instead of `RETRY_STATE_MAXIMUM_ATTEMPTS_REACHED`. An empty query is not:
    an expression can resolve to nothing for one item and fine for the next, so
    the bounded retry is worth having. Both are still `ValueError` subclasses,
    which is what keeps every handler written before this working.
    """
    unset, _ = _ctx(params={"kb_id": ""})
    with pytest.raises(NodeConfigurationError):
        await KnowledgeSearchNode().execute(unset)

    deleted, _ = _ctx(seeded=False)
    with pytest.raises(NodeConfigurationError):
        await KnowledgeSearchNode().execute(deleted)

    empty, _ = _ctx(params={"query": "  "})
    with pytest.raises(ValueError) as caught:
        await KnowledgeSearchNode().execute(empty)
    assert not isinstance(caught.value, NodeConfigurationError)


async def test_no_retriever_configured_raises_rather_than_returning_nothing() -> None:
    """The most misleading failure this node could have is looking like an empty
    knowledge base, so an unconfigured runtime raises instead."""
    ctx = FakeExecutionContext(workspace_id=WS, params={"kb_id": KB, "query": "refunds"})
    with pytest.raises(RuntimeError, match="knowledge is not available"):
        await KnowledgeSearchNode().execute(ctx)


async def test_explain_ranks_are_omitted_unless_present() -> None:
    """Absent rather than emitted as nulls that every downstream item carries."""
    items, _ = await _run()
    assert "dense_rank" not in items[0].json_


async def test_also_search_federates_and_marks_each_match_with_its_base() -> None:
    """The bases ticked under "Also search" are searched with the node's own,
    as one list. Searched once, not once per base, and each match says where
    it came from."""
    ctx, retriever = _ctx(
        params={"kb_ids": ["kb_policies", KB, ""], "output": "single"},
        items=[Item.model_validate({"json": {}})],
    )
    retriever.seed(WS, "kb_policies", ["Refunds need a receipt."])
    outputs = await KnowledgeSearchNode().execute(ctx)
    (call,) = retriever.calls
    assert call["kb_ids"] == [KB, "kb_policies"]
    (item,) = outputs["main"]
    assert {chunk["kb_id"] for chunk in item.json_["chunks"]} == {KB, "kb_policies"}


async def test_without_also_search_the_call_is_unchanged() -> None:
    _, retriever = await _run(params={"kb_ids": []})
    (call,) = retriever.calls
    assert "kb_ids" not in call


async def test_search_rounds_ask_for_a_deep_search_only_above_one() -> None:
    _, retriever = await _run(params={"max_rounds": 3})
    assert retriever.calls[0]["max_rounds"] == 3
    _, retriever = await _run(params={"max_rounds": 1})
    assert "max_rounds" not in retriever.calls[0]


def test_round_lines_say_what_each_round_did() -> None:
    from tamtree_nodes.knowledge.rag import _round_line

    assert _round_line({"round": 1, "queries": ["q"], "new": 2, "follow_up": ["x"]}) == (
        'Round 1: searched "q" — 2 new; searching again for "x"'
    )
    assert _round_line({"round": 2, "queries": ["x"], "new": 0, "stop": "nothing_new"}) == (
        'Round 2: searched "x" — 0 new; stopped: nothing new was found'
    )


def test_manifest_shape() -> None:
    manifest = KnowledgeSearchNode.manifest
    assert manifest.name == "tamtree.knowledge_search"
    params = {param.name: param for param in manifest.params}
    assert params["kb_id"].load_options_method == "listKnowledgeBases"
    assert params["kb_ids"].type == "multi_options"
    assert params["kb_ids"].load_options_method == "listKnowledgeBases"
    assert params["query"].default == "{{ $json['query'] }}"
    # The balance only applies where two ranked lists are fused.
    assert params["alpha"].display_options == {"show": {"mode": ["hybrid"]}}
    mode_options = params["mode"].options or []
    assert [option.value for option in mode_options] == [
        "kb_default",
        "hybrid",
        "dense",
        "keyword",
    ]


# ---------------------------------------------------------------------------
# `tamtree.knowledge_upsert` and `tamtree.knowledge_chunk`.


def _upsert_ctx(
    *,
    params: dict[str, Any] | None = None,
    items: list[Item] | None = None,
    seeded: bool = True,
) -> tuple[FakeExecutionContext, FakeIndexer]:
    indexer = FakeIndexer()
    if seeded:
        indexer.seed(WS, KB)
    ctx = FakeExecutionContext(
        workspace_id=WS,
        inputs={"main": items if items is not None else []},
        params={"kb_id": KB, "text": "hello"} | (params or {}),
        indexer=indexer,
    )
    return ctx, indexer


async def _upsert(**kwargs: Any) -> tuple[list[Item], FakeIndexer]:
    ctx, indexer = _upsert_ctx(**kwargs)
    outputs = await KnowledgeUpsertNode().execute(ctx)
    return outputs["main"], indexer


class TestKnowledgeUpsertNodeContract(NodeContract):
    def make_node(self) -> KnowledgeUpsertNode:
        return KnowledgeUpsertNode()

    def make_context(self) -> FakeExecutionContext:
        ctx, _ = _upsert_ctx(items=[Item.model_validate({"json": {"a": 1}})])
        return ctx


class TestKnowledgeChunkNodeContract(NodeContract):
    def make_node(self) -> KnowledgeChunkNode:
        return KnowledgeChunkNode()

    def make_context(self) -> FakeExecutionContext:
        # No seam at all: a pure function of the chunker, which is exactly why
        # it is worth having as its own step.
        return FakeExecutionContext(
            workspace_id=WS,
            inputs={"main": [Item.model_validate({"json": {"text": "One. Two."}})]},
            params={"text": "One. Two."},
        )


async def test_upsert_passes_the_input_item_through_with_the_outcome() -> None:
    """A step that swallowed its input would break every downstream expression
    an author had already written against it."""
    items, _ = await _upsert(items=[Item.model_validate({"json": {"ticket": 7}})])
    assert len(items) == 1
    assert items[0].json_["ticket"] == 7
    assert items[0].json_["kb_id"] == KB
    assert items[0].json_["document_id"]
    assert items[0].json_["chunk_count"] == 1


async def test_upsert_sends_every_item_in_one_call() -> None:
    """Not one call per item, unlike the search node: items sharing a `doc_key`
    are one document, and separate calls would make each replace the last."""
    items = [
        Item.model_validate({"json": {"n": 1}}),
        Item.model_validate({"json": {"n": 2}}),
    ]
    outputs, indexer = await _upsert(items=items)
    assert len(indexer.calls) == 1
    assert len(indexer.calls[0]["items"]) == 2
    assert len(outputs) == 2


async def test_upsert_is_idempotent_on_doc_key() -> None:
    """The whole reason `doc_key` exists: a pipeline on a schedule must leave
    the knowledge base holding one copy, not one per run."""
    for _ in range(3):
        ctx, indexer = _upsert_ctx(
            params={"doc_key": "handbook", "text": "Refunds take 30 days."},
            items=[Item.model_validate({"json": {}})],
        )
        await KnowledgeUpsertNode().execute(ctx)
    assert indexer.chunks(WS, KB, "handbook") == ["Refunds take 30 days."]


async def test_upsert_carries_run_and_node_provenance() -> None:
    """What the knowledge page reads back as "fed by workflow", and what makes a redaction
    here attributable to the run that caused it."""
    _, indexer = await _upsert(items=[Item.model_validate({"json": {}})])
    assert indexer.calls[0]["run_id"] == "run_test"
    assert indexer.calls[0]["node_id"] == "node_test"


async def test_upsert_forwards_pre_chunked_items_unsplit() -> None:
    """`is_chunk` rides on the *item*, not on a node setting, so a stream mixing
    split and unsplit items does the right thing for each."""
    _, indexer = await _upsert(
        params={"text": "One.\n\nTwo."},
        items=[Item.model_validate({"json": {"is_chunk": True}})],
    )
    sent: list[IndexItem] = indexer.calls[0]["items"]
    assert sent[0].is_chunk is True
    # The fake splits unflagged text on blank lines and stores flagged text as
    # it stands, so one stored piece is the assertion that nothing re-split it.
    assert list(indexer.documents.values()) == [["One.\n\nTwo."]]


async def test_upsert_reads_metadata_and_doc_key_per_item() -> None:
    _, indexer = await _upsert(
        params={"metadata": '{"team": "billing"}', "doc_key": "faq"},
        items=[Item.model_validate({"json": {}})],
    )
    sent: IndexItem = indexer.calls[0]["items"][0]
    assert sent.metadata == {"team": "billing"}
    assert sent.doc_key == "faq"


async def test_upsert_skips_items_whose_text_resolved_empty() -> None:
    """Data-dependent, not fatal: a blank row in a spreadsheet must not fail the
    run, and the item is dropped rather than indexed as an empty document."""
    ctx = FakeExecutionContext(
        workspace_id=WS,
        inputs={"main": [Item.model_validate({"json": {}})]},
        params={"kb_id": KB, "text": "  "},
        indexer=_seeded_indexer(),
    )
    outputs = await KnowledgeUpsertNode().execute(ctx)
    assert outputs["main"] == []


async def test_upsert_with_no_input_items_is_not_an_error() -> None:
    """An upstream filter matching nothing is a normal Tuesday, not a red run."""
    outputs, indexer = await _upsert(items=[])
    assert outputs == []
    assert indexer.calls == []


class _PerItemContext(FakeExecutionContext):
    """A context whose `kb_id` really does differ per item.

    `FakeExecutionContext.param` returns the stored value verbatim rather than
    resolving expressions, so an expression-driven test would prove nothing
    about the node. This resolves `kb_id` off the item the way the engine's
    context does, which is what the branch under test reacts to.
    """

    def param(self, name: str, item: Item | None = None) -> Any:
        if name == "kb_id" and item is not None:
            return item.json_.get("kb")
        return super().param(name, item)


async def test_upsert_refuses_more_than_one_knowledge_base_per_step() -> None:
    """Per-KB batching, config and drift guards are a different node. Refusing
    beats silently indexing everything into whichever KB came first."""
    ctx = _PerItemContext(
        workspace_id=WS,
        inputs={
            "main": [
                Item.model_validate({"json": {"kb": KB}}),
                Item.model_validate({"json": {"kb": "kb_other"}}),
            ]
        },
        params={"text": "hello"},
        indexer=_seeded_indexer(),
    )
    with pytest.raises(NodeConfigurationError, match="one knowledge base"):
        await KnowledgeUpsertNode().execute(ctx)


async def test_upsert_missing_kb_is_a_configuration_error() -> None:
    ctx, _ = _upsert_ctx(params={"kb_id": ""}, items=[Item.model_validate({"json": {}})])
    with pytest.raises(NodeConfigurationError, match="Choose a knowledge base"):
        await KnowledgeUpsertNode().execute(ctx)


async def test_upsert_unknown_kb_is_a_configuration_error() -> None:
    """A deleted knowledge base is not coming back mid-run, so retrying only
    delays the failure and buries the message."""
    ctx, _ = _upsert_ctx(seeded=False, items=[Item.model_validate({"json": {}})])
    with pytest.raises(NodeConfigurationError, match="was not found in this workspace"):
        await KnowledgeUpsertNode().execute(ctx)


async def test_upsert_without_an_indexer_raises_rather_than_reporting_success() -> None:
    """The mirror of the search node's rule: an upsert that quietly indexed
    nothing reports success and leaves a knowledge base nobody can explain."""
    ctx = FakeExecutionContext(
        workspace_id=WS,
        inputs={"main": [Item.model_validate({"json": {}})]},
        params={"kb_id": KB, "text": "hello"},
    )
    with pytest.raises(RuntimeError, match="indexing is not available"):
        await KnowledgeUpsertNode().execute(ctx)


def _seeded_indexer() -> FakeIndexer:
    indexer = FakeIndexer()
    indexer.seed(WS, KB)
    indexer.seed(WS, "kb_other")
    return indexer


async def test_chunk_emits_one_item_per_piece_flagged_as_chunked() -> None:
    ctx = FakeExecutionContext(
        workspace_id=WS,
        inputs={"main": [Item.model_validate({"json": {"ticket": 3}})]},
        params={"text": "One. " * 60 + "Last sentence.", "strategy": "fixed", "target_tokens": 20},
    )
    outputs = await KnowledgeChunkNode().execute(ctx)
    assert len(outputs["main"]) > 1
    assert all(item.json_["is_chunk"] is True for item in outputs["main"])
    # The input rides through, so a downstream upsert can still key off it.
    assert outputs["main"][0].json_["ticket"] == 3
    assert [item.json_["ord"] for item in outputs["main"]] == list(range(len(outputs["main"])))


async def test_chunk_whole_strategy_keeps_one_piece() -> None:
    ctx = FakeExecutionContext(
        workspace_id=WS,
        inputs={"main": [Item.model_validate({"json": {}})]},
        params={"text": "One. Two. Three.", "strategy": "whole"},
    )
    outputs = await KnowledgeChunkNode().execute(ctx)
    assert [item.json_["text"] for item in outputs["main"]] == ["One. Two. Three."]


async def test_chunk_skips_empty_text() -> None:
    ctx = FakeExecutionContext(
        workspace_id=WS,
        inputs={"main": [Item.model_validate({"json": {}})]},
        params={"text": "   "},
    )
    assert await KnowledgeChunkNode().execute(ctx) == {"main": []}


async def test_chunk_falls_back_rather_than_failing_on_a_cleared_number() -> None:
    """A cleared number box reads as 0, and refusing to run teaches nobody
    anything the fallback does not — the same posture `_as_k` takes."""
    ctx = FakeExecutionContext(
        workspace_id=WS,
        inputs={"main": [Item.model_validate({"json": {}})]},
        params={"text": "One. Two.", "target_tokens": 0, "overlap_pct": ""},
    )
    outputs = await KnowledgeChunkNode().execute(ctx)
    assert outputs["main"]


def test_the_knowledge_group_is_the_canvas_vector_surface() -> None:
    """All three sit in the palette's **Knowledge** section, and that
    section is the whole of what a workflow can do to a vector store.

    Worth pinning as a set rather than one by one: the claim is not "these are
    categorized" but "these and nothing else", and the way that breaks is a
    fourth node arriving with a `kb_id` and a category nobody thought about.
    `Core` — where all three started — is not even in the palette's
    `CATEGORY_ORDER`, so they sorted below every named section.
    """
    from tamtree_nodes import UTILITY_NODES

    knowledge = {
        node.manifest.name for node in UTILITY_NODES if node.manifest.category == "Knowledge"
    }
    assert knowledge == {
        "tamtree.knowledge_search",
        "tamtree.knowledge_upsert",
        "tamtree.knowledge_chunk",
        # The retrieve node reads through the same seam and binds the same
        # way; it was already here and belongs to the group.
        "tamtree.retrieve",
    }
    # Every one of them either names a knowledge base or names nothing at all.
    # None names a model or a store, which is the rule made checkable.
    for node in UTILITY_NODES:
        if node.manifest.category != "Knowledge":
            continue
        names = {param.name for param in node.manifest.params}
        assert not (names & {"embed_profile", "vector_store", "model", "collection"})


def test_write_node_manifests() -> None:
    upsert = KnowledgeUpsertNode.manifest
    assert upsert.name == "tamtree.knowledge_upsert"
    params = {param.name: param for param in upsert.params}
    # The same first-party lookup the search node uses, so the two offer one list.
    assert params["kb_id"].load_options_method == "listKnowledgeBases"
    assert params["text"].default == "{{ $json['text'] }}"
    # `append` was specced and deliberately not shipped: it would make a re-run
    # non-idempotent, which is the property `doc_key` exists to give.
    assert [option.value for option in params["mode"].options or []] == ["replace_document"]

    chunk = KnowledgeChunkNode.manifest
    assert chunk.name == "tamtree.knowledge_chunk"
    # No `kb_id`: this node touches no knowledge base, which is what lets an
    # author inspect the pieces before anything is indexed.
    assert "kb_id" not in {param.name for param in chunk.params}
