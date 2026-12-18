"""Re-rankers: the two implementations and the contract they satisfy.

What is pinned here is the *plumbing and the failure posture*, not ranking
quality. A re-ranker improves an ordering that was already usable, so the
property that matters most is the one every test below circles: nothing it can
do turns a working search into a failed one.
"""

from typing import Any
from unittest.mock import patch

import pytest
from tamtree_ai.providers.aws_role_credentials import AwsRoleReference, register_aws_role_source
from tamtree_ai.providers.rerankers import LiteLlmReranker, LlmReranker, _parse_scores
from tamtree_plugin_sdk import AwsCredentials
from tamtree_plugin_sdk.testing.contracts import RerankerContract
from tamtree_plugin_sdk.vectorstore import Chunk, ScoredChunk

_CHAT_PROFILE: dict[str, Any] = {
    "id": "11111111-1111-1111-1111-111111111111",
    "name": "chat",
    "provider": "openai",
    "model": "gpt-test",
    "params": {},
    "api_key": "sk-test",
}
_FAKE_PROFILE: dict[str, Any] = {**_CHAT_PROFILE, "name": "fake", "provider": "fake"}


def _candidates(count: int = 3) -> list[ScoredChunk]:
    return [
        ScoredChunk(
            chunk=Chunk(id=f"c{i}", document_id="d1", ord=i, text=f"passage {i}", embedding=None),
            score=1.0 - i / 10,
        )
        for i in range(count)
    ]


class TestLlmRerankerContract(RerankerContract):
    """The SDK's conformance suite, against the fallback implementation."""

    def make_reranker(self) -> LlmReranker:
        return LlmReranker()


class TestLiteLlmRerankerContract(RerankerContract):
    def make_reranker(self) -> LiteLlmReranker:
        return LiteLlmReranker()


# -- the chat-model fallback ---------------------------------------------------


async def test_the_fake_profile_reranks_deterministically() -> None:
    """Offline determinism. Reversed rather than unchanged, so a test can
    tell from the result alone that a second pass actually ran."""
    result = await LlmReranker().rerank("ws", "q", _candidates(3), top_n=3, profile=_FAKE_PROFILE)
    assert [c.chunk.id for c in result] == ["c2", "c1", "c0"]


async def test_scores_from_the_model_decide_the_order() -> None:
    with patch("tamtree_ai.providers.rerankers.build_router") as router:
        router.return_value.acompletion = _completion('{"1": 2, "2": 9, "3": 5}')
        result = await LlmReranker().rerank(
            "ws", "q", _candidates(3), top_n=3, profile=_CHAT_PROFILE
        )
    assert [c.chunk.id for c in result] == ["c1", "c2", "c0"]
    assert [c.score for c in result] == [9.0, 5.0, 2.0]


async def test_an_unscored_candidate_keeps_a_place_at_the_bottom() -> None:
    """A model that skipped a passage has said nothing about it. Dropping it
    would let a lazy answer silently shrink the result set."""
    with patch("tamtree_ai.providers.rerankers.build_router") as router:
        router.return_value.acompletion = _completion('{"1": 4}')
        result = await LlmReranker().rerank(
            "ws", "q", _candidates(3), top_n=3, profile=_CHAT_PROFILE
        )
    assert [c.chunk.id for c in result] == ["c0", "c1", "c2"]
    assert len(result) == 3


@pytest.mark.parametrize("content", ["not json at all", "", '["a", "b"]', '{"nope": "nope"}'])
async def test_an_unusable_answer_keeps_the_retrieval_order(content: str) -> None:
    """A scoring pass that produced nothing usable must not reorder anything,
    least of all randomly."""
    with patch("tamtree_ai.providers.rerankers.build_router") as router:
        router.return_value.acompletion = _completion(content)
        result = await LlmReranker().rerank(
            "ws", "q", _candidates(3), top_n=2, profile=_CHAT_PROFILE
        )
    assert [c.chunk.id for c in result] == ["c0", "c1"]


async def test_a_provider_error_keeps_the_retrieval_order() -> None:
    """The thing it was asked to improve was already correct."""
    with patch("tamtree_ai.providers.rerankers.build_router", side_effect=RuntimeError("boom")):
        result = await LlmReranker().rerank(
            "ws", "q", _candidates(3), top_n=3, profile=_CHAT_PROFILE
        )
    assert [c.chunk.id for c in result] == ["c0", "c1", "c2"]


async def test_no_profile_is_a_no_op_rather_than_a_failure() -> None:
    """Registered as an option; an option that raises because it was not
    configured is worse than one that does nothing."""
    result = await LlmReranker().rerank("ws", "q", _candidates(3), top_n=2, profile=None)
    assert [c.chunk.id for c in result] == ["c0", "c1"]


def test_scores_parse_out_of_a_fenced_block() -> None:
    assert _parse_scores('```json\n{"1": 3}\n```') == {1: 3.0}
    assert _parse_scores("garbage") == {}


# -- the gateway implementation ------------------------------------------------


async def test_the_gateway_result_order_is_honoured() -> None:
    with patch("litellm.arerank", _arerank([{"index": 2, "relevance_score": 0.9}])):
        result = await LiteLlmReranker().rerank(
            "ws", "q", _candidates(3), top_n=3, profile=_CHAT_PROFILE
        )
    assert [c.chunk.id for c in result] == ["c2"]
    assert result[0].score == pytest.approx(0.9)


async def test_an_index_outside_the_candidates_is_dropped_not_invented() -> None:
    """A reranker may never invent a candidate — the Protocol's own words — so a
    malformed index is a dropped entry, not a new one."""
    with patch(
        "litellm.arerank",
        _arerank([{"index": 99, "relevance_score": 1.0}, {"index": 1, "relevance_score": 0.4}]),
    ):
        result = await LiteLlmReranker().rerank(
            "ws", "q", _candidates(3), top_n=3, profile=_CHAT_PROFILE
        )
    assert [c.chunk.id for c in result] == ["c1"]


async def test_a_gateway_failure_keeps_the_retrieval_order() -> None:
    with patch("litellm.arerank", side_effect=RuntimeError("no rerank endpoint")):
        result = await LiteLlmReranker().rerank(
            "ws", "q", _candidates(3), top_n=2, profile=_CHAT_PROFILE
        )
    assert [c.chunk.id for c in result] == ["c0", "c1"]


async def test_a_keyless_bedrock_profile_never_reaches_the_gateway() -> None:
    """The one LiteLLM call outside the Router keeps the no-host-credential
    rule too: no key pair, no call — the retrieval order stands."""
    profile = {**_CHAT_PROFILE, "provider": "bedrock", "api_key": None}
    with patch("litellm.arerank", side_effect=AssertionError("must not be called")):
        result = await LiteLlmReranker().rerank("ws", "q", _candidates(3), top_n=2, profile=profile)
    assert [c.chunk.id for c in result] == ["c0", "c1"]


async def test_bedrock_keys_reach_the_gateway() -> None:
    seen: dict[str, Any] = {}

    async def _call(**kwargs: Any) -> Any:
        seen.update(kwargs)
        return await _arerank([{"index": 0, "relevance_score": 0.5}])()

    keys = {"aws_access_key_id": "AKIA", "aws_secret_access_key": "s"}
    profile = {**_CHAT_PROFILE, "provider": "bedrock", "api_key": None, "credential_params": keys}
    with patch("litellm.arerank", _call):
        await LiteLlmReranker().rerank("ws", "q", _candidates(3), top_n=1, profile=profile)
    assert seen["aws_access_key_id"] == "AKIA"
    assert seen["aws_secret_access_key"] == "s"
    assert seen["aws_region_name"] == "us-east-1"  # the default, not the host's AWS_REGION
    # Blank, so LiteLLM never fills it from the host's AWS_SESSION_TOKEN.
    assert seen["aws_session_token"] == ""


async def test_a_role_backed_bedrock_profile_reaches_the_gateway_with_the_roles_keys() -> None:
    """The direct `arerank` runs no Router deployment hook, so the reranker swaps
    the role reference for keys itself — without that it signs with nothing,
    AWS refuses, and the fallback quietly keeps the retrieval order."""
    asked: list[tuple[str, str]] = []
    seen: dict[str, Any] = {}

    async def _source(reference: AwsRoleReference, region: str) -> AwsCredentials:
        asked.append((reference.role_arn, region))
        return AwsCredentials(access_key_id="ASIA", secret_access_key="role-s", session_token="t")

    async def _call(**kwargs: Any) -> Any:
        seen.update(kwargs)
        return await _arerank([{"index": 2, "relevance_score": 0.9}])()

    role = {
        "connection_id": "c1",
        "role_arn": "arn:aws:iam::123456789012:role/tamtree-bedrock-x",
        "external_id": "tamtree-x",
    }
    profile = {
        **_CHAT_PROFILE,
        "provider": "bedrock",
        "api_key": None,
        "params": {"aws_region_name": "us-west-2"},
        "aws_role": role,
    }
    register_aws_role_source(_source)
    try:
        with patch("litellm.arerank", _call):
            result = await LiteLlmReranker().rerank(
                "ws", "q", _candidates(3), top_n=1, profile=profile
            )
    finally:
        register_aws_role_source(None)
    assert [c.chunk.id for c in result] == ["c2"]  # the gateway's order, not the fallback
    assert asked == [(role["role_arn"], "us-west-2")]
    assert (seen["aws_access_key_id"], seen["aws_secret_access_key"]) == ("ASIA", "role-s")
    assert seen["aws_session_token"] == "t"
    assert "tamtree_aws_role" not in seen  # the reference never reaches the provider


def _completion(content: str) -> Any:
    async def _call(**_: Any) -> Any:
        from types import SimpleNamespace

        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    return _call


def _arerank(results: list[dict[str, Any]]) -> Any:
    async def _call(**_: Any) -> Any:
        from types import SimpleNamespace

        return SimpleNamespace(results=results)

    return _call
