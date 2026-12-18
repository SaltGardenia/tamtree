"""The built-in query transforms.

Each is held to the family's contract kit, and each one's own promise is checked
against a scripted model answer: what it sends, how it reads a messy reply, and
that it falls back to the question as asked rather than to nothing.
"""

from tamtree_ai.retrieval.query_transforms import (
    QUERY_TRANSFORMS,
    CondenseTransform,
    DecomposeTransform,
    HydeTransform,
    MultiQueryTransform,
)
from tamtree_plugin_sdk.pipeline import ConversationTurn, QueryTransform
from tamtree_plugin_sdk.testing import FakePipelineContext, QueryTransformContract

Q = "what is the refund window?"


class TestCondenseTransform(QueryTransformContract):
    def make_transform(self) -> QueryTransform:
        return CondenseTransform()


class TestMultiQueryTransform(QueryTransformContract):
    def make_transform(self) -> QueryTransform:
        return MultiQueryTransform()


class TestDecomposeTransform(QueryTransformContract):
    def make_transform(self) -> QueryTransform:
        return DecomposeTransform()


class TestHydeTransform(QueryTransformContract):
    def make_transform(self) -> QueryTransform:
        return HydeTransform()


def test_every_builtin_is_registered_under_its_name() -> None:
    assert sorted(t.name for t in QUERY_TRANSFORMS) == [
        "condense",
        "decompose",
        "hyde",
        "multi_query",
    ]
    # `manifest` is optional in the QueryTransform contract, so read it from
    # the concrete classes, which are exactly the entry-point list.
    builtins = (CondenseTransform, DecomposeTransform, HydeTransform, MultiQueryTransform)
    assert set(builtins) == set(QUERY_TRANSFORMS)
    assert all(t.manifest.cost_hint == "llm_per_query" for t in builtins)


async def test_condense_without_a_conversation_calls_no_model() -> None:
    ctx = FakePipelineContext()
    variants = await CondenseTransform().transform(Q, [], ctx, {})
    assert [(v.text, v.kind) for v in variants] == [(Q, "original")]
    assert ctx.prompts == []


async def test_condense_replaces_the_follow_up_with_the_standalone_question() -> None:
    ctx = FakePipelineContext(completion="Refund window for the Pro plan\n")
    history = [
        ConversationTurn(role="user", text="Tell me about the Pro plan"),
        ConversationTurn(role="assistant", text="Pro costs $20 a month."),
    ]
    variants = await CondenseTransform().transform("and refunds?", history, ctx, {"turns": 1})
    # No `original`: the follow-up is replaced, not searched beside the rewrite.
    assert [(v.text, v.kind) for v in variants] == [("Refund window for the Pro plan", "rewrite")]
    (sent,) = ctx.prompts
    assert "Pro costs $20" in sent["prompt"] and "Tell me about" not in sent["prompt"]


async def test_multi_query_reads_a_messy_list_and_keeps_the_question() -> None:
    reply = '1. "refund period"\n- refund window\n\n* how long to return an item\n4) extra\n'
    ctx = FakePipelineContext(completion=reply)
    variants = await MultiQueryTransform().transform(Q, [], ctx, {"n": 3, "profile": "fast"})
    assert [(v.text, v.kind) for v in variants] == [
        (Q, "original"),
        ("refund period", "rewrite"),
        ("refund window", "rewrite"),
        ("how long to return an item", "rewrite"),
    ]
    assert ctx.prompts[0]["profile"] == "fast"


async def test_multi_query_drops_a_repeat_of_the_question_and_clamps_n() -> None:
    reply = "\n".join([Q.upper(), *(f"variant {i}" for i in range(9))])
    variants = await MultiQueryTransform().transform(
        Q, [], FakePipelineContext(completion=reply), {"n": 50}
    )
    assert variants[0].kind == "original"
    assert [v.text for v in variants[1:]] == [f"variant {i}" for i in range(5)]


async def test_decompose_returns_sub_questions_beside_the_question() -> None:
    reply = "What is the refund window?\nWho pays return shipping?"
    variants = await DecomposeTransform().transform(
        "refund window and who pays shipping?", [], FakePipelineContext(completion=reply), {}
    )
    assert [v.kind for v in variants] == ["original", "sub_question", "sub_question"]


async def test_hyde_searches_a_draft_answer_beside_the_question() -> None:
    reply = "Refunds are available\nwithin 30 days of purchase."
    variants = await HydeTransform().transform(
        Q, [], FakePipelineContext(completion=reply), {"weight": 0.5}
    )
    assert [(v.text, v.kind, v.weight) for v in variants] == [
        (Q, "original", 1.0),
        ("Refunds are available within 30 days of purchase.", "hypothetical", 0.5),
    ]


async def test_an_empty_answer_is_the_question_alone() -> None:
    for transform in (MultiQueryTransform(), DecomposeTransform(), HydeTransform()):
        variants = await transform.transform(Q, [], FakePipelineContext(completion=""), {})
        assert [(v.text, v.kind) for v in variants] == [(Q, "original")]
