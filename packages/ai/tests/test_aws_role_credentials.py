"""A role-backed Bedrock profile gets its keys from the deployment hook on
every async call (`aws_role_credentials`), and fails closed everywhere else.

Nothing touches the network: the signer's credentials are read off
`BaseAWSLLM.get_credentials`, and the signed request is caught at the HTTP
handler before it leaves."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import litellm
import pytest
from litellm.llms.bedrock.base_aws_llm import BaseAWSLLM
from tamtree_ai.providers.aws_role_credentials import (
    ROLE_REFERENCE,
    AwsRoleCredentialError,
    AwsRoleReference,
    register_aws_role_source,
)
from tamtree_ai.providers.chat_model import TamtreeChatModel
from tamtree_ai.providers.models import ModelProfile, build_router, missing_credential, model_list
from tamtree_ai.providers.rerankers import LiteLlmReranker
from tamtree_plugin_sdk import AwsCredentials
from tamtree_plugin_sdk.vectorstore import Chunk, ScoredChunk

_ROLE = AwsRoleReference(
    connection_id="22222222-2222-2222-2222-222222222222",
    role_arn="arn:aws:iam::123456789012:role/tamtree-bedrock",
    external_id="tamtree-ext-1",
)
_ROLE_KEYS = AwsCredentials(
    access_key_id="ASIAROLE", secret_access_key="role-secret", session_token="role-token"
)


def _role_profile(**overrides: Any) -> ModelProfile:
    fields: dict[str, Any] = {
        "id": "11111111-1111-1111-1111-111111111111",
        "name": "Bedrock_Haiku",
        "provider": "bedrock",
        "model": "us.anthropic.claude-haiku-4-5",
        "params": {"aws_region_name": "eu-central-1"},
        "aws_role": _ROLE,
    }
    fields.update(overrides)
    return ModelProfile.model_validate(fields)


@pytest.fixture
def source() -> Iterator[list[tuple[AwsRoleReference, str]]]:
    """A registered source that records what it was asked for."""
    asked: list[tuple[AwsRoleReference, str]] = []

    async def _source(reference: AwsRoleReference, region: str) -> AwsCredentials:
        asked.append((reference, region))
        return _ROLE_KEYS

    register_aws_role_source(_source)
    yield asked
    register_aws_role_source(None)


@pytest.fixture
def host_aws(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host's own AWS identity, which a model call must never use."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAHOST")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "host-secret")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "host-token")


class _Signed:
    """What the Bedrock signer was given, and the request it signed."""

    def __init__(self) -> None:
        self.credential_kwargs: dict[str, Any] = {}
        self.credentials: Any = None
        self.headers: set[str] = set()
        self.body: str = ""


@pytest.fixture
def signed() -> Iterator[_Signed]:
    seen = _Signed()
    real_get_credentials = BaseAWSLLM.get_credentials

    def spy_credentials(self: BaseAWSLLM, *args: Any, **kwargs: Any) -> Any:
        seen.credential_kwargs = kwargs
        seen.credentials = real_get_credentials(self, *args, **kwargs)
        return seen.credentials

    async def capture_post(self: Any, url: str, *args: Any, **kwargs: Any) -> None:
        seen.headers = {name.lower() for name in (kwargs.get("headers") or {})}
        seen.body = str(kwargs.get("data") or kwargs.get("json") or "")
        raise RuntimeError("captured")  # no network

    with (
        patch.object(BaseAWSLLM, "get_credentials", spy_credentials),
        patch("litellm.llms.custom_httpx.http_handler.AsyncHTTPHandler.post", capture_post),
    ):
        yield seen


def _assert_signed_with_role_keys(seen: _Signed) -> None:
    assert seen.credentials is not None, "the request was never signed"
    assert seen.credentials.access_key == "ASIAROLE"
    assert seen.credentials.secret_key == "role-secret"
    assert seen.credentials.token == "role-token"
    assert "x-amz-security-token" in seen.headers
    # The reference is swapped out before LiteLLM sees it, never sent on.
    assert ROLE_REFERENCE not in seen.credential_kwargs
    assert ROLE_REFERENCE not in seen.body
    assert _ROLE.external_id not in seen.body


# -- profile params ---------------------------------------------------------------


def test_a_role_backed_profile_carries_the_reference_and_empty_keys() -> None:
    profile = _role_profile()
    assert missing_credential(profile) is None
    [deployment] = model_list([profile])
    params = deployment["litellm_params"]
    assert params[ROLE_REFERENCE] == _ROLE.model_dump()
    # Empty, not absent: a call the hook never saw is signed with nothing.
    assert params["aws_access_key_id"] == ""
    assert params["aws_secret_access_key"] == ""
    assert params["aws_session_token"] == ""
    assert params["aws_region_name"] == "eu-central-1"


def test_the_role_wins_over_stored_keys() -> None:
    profile = _role_profile(
        credential_params={"aws_access_key_id": "AKIA", "aws_secret_access_key": "s"}
    )
    [deployment] = model_list([profile])
    assert deployment["litellm_params"]["aws_access_key_id"] == ""


# -- the hook ---------------------------------------------------------------------


async def test_completion_is_signed_with_the_role_keys(
    source: list[tuple[AwsRoleReference, str]], host_aws: None, signed: _Signed
) -> None:
    router = build_router([_role_profile()])
    with pytest.raises(Exception, match="captured"):
        await router.acompletion(
            model="Bedrock_Haiku", messages=[{"role": "user", "content": "hi"}], num_retries=0
        )
    assert source == [(_ROLE, "eu-central-1")]
    _assert_signed_with_role_keys(signed)


async def test_streaming_is_signed_with_the_role_keys(
    source: list[tuple[AwsRoleReference, str]], host_aws: None, signed: _Signed
) -> None:
    router = build_router([_role_profile()])
    with pytest.raises(Exception, match="captured"):
        response = await router.acompletion(
            model="Bedrock_Haiku",
            messages=[{"role": "user", "content": "hi"}],
            stream=True,
            num_retries=0,
        )
        async for _ in response:
            pass
    _assert_signed_with_role_keys(signed)


async def test_embedding_is_signed_with_the_role_keys(
    source: list[tuple[AwsRoleReference, str]], host_aws: None, signed: _Signed
) -> None:
    profile = _role_profile(
        name="Titan", model="amazon.titan-embed-text-v2:0", modality="embedding"
    )
    router = build_router([profile])
    with pytest.raises(Exception, match="captured"):
        await router.aembedding(model="Titan", input=["ping"], num_retries=0)
    _assert_signed_with_role_keys(signed)


async def test_rerank_is_signed_with_the_role_keys(
    source: list[tuple[AwsRoleReference, str]], host_aws: None, signed: _Signed
) -> None:
    profile = _role_profile(name="Rerank", model="amazon.rerank-v1:0", modality="rerank")
    candidates = [
        ScoredChunk(
            chunk=Chunk(id=f"c{i}", document_id="d1", ord=i, text=f"passage {i}", embedding=None),
            score=1.0,
        )
        for i in range(2)
    ]
    # The reranker keeps the retrieval order on any failure, the captured
    # request included, so the evidence is what was signed.
    await LiteLlmReranker().rerank(
        "ws", "q", candidates, top_n=1, profile=profile.model_dump(mode="json")
    )
    _assert_signed_with_role_keys(signed)


async def test_with_no_source_a_role_backed_call_is_refused(
    host_aws: None, signed: _Signed
) -> None:
    router = build_router([_role_profile()])
    with pytest.raises(Exception, match="nothing in this process can assume one"):
        await router.acompletion(
            model="Bedrock_Haiku", messages=[{"role": "user", "content": "hi"}], num_retries=0
        )
    assert signed.credentials is None  # never signed at all


async def test_a_bedrock_call_with_neither_keys_nor_role_is_refused(
    host_aws: None, signed: _Signed
) -> None:
    """Outside the Router (which refuses to build such a profile), the hook is
    the last line: no keys and no role means no call, not the host's keys."""
    with pytest.raises(Exception, match="neither access keys nor an AWS role"):
        await litellm.acompletion(
            model="bedrock/us.anthropic.claude-haiku-4-5",
            messages=[{"role": "user", "content": "hi"}],
            aws_region_name="us-east-1",
            num_retries=0,
        )
    assert signed.credentials is None


async def test_without_the_hook_a_role_backed_call_is_signed_with_nothing(
    monkeypatch: pytest.MonkeyPatch, source: list[Any], host_aws: None, signed: _Signed
) -> None:
    """Fail closed: if the hook never ran, the empty keys are what LiteLLM
    signs with, so AWS refuses the call. The host's keys are never used."""
    monkeypatch.setattr(litellm, "callbacks", [])
    router = build_router([_role_profile()])
    with pytest.raises(Exception, match="captured"):
        await router.acompletion(
            model="Bedrock_Haiku", messages=[{"role": "user", "content": "hi"}], num_retries=0
        )
    assert source == []
    assert signed.credentials.access_key == ""
    assert signed.credentials.secret_key == ""
    assert not signed.credentials.token
    assert "x-amz-security-token" not in signed.headers


def test_the_sync_path_refuses_a_role_backed_profile(source: list[Any], signed: _Signed) -> None:
    chat = TamtreeChatModel(router=build_router([_role_profile()]), model="Bedrock_Haiku")
    with pytest.raises(AwsRoleCredentialError, match="async-only"):
        chat.invoke("hi")
    with pytest.raises(AwsRoleCredentialError, match="async-only"):
        next(iter(chat.stream("hi")))
    assert signed.credentials is None


async def test_a_role_on_another_provider_is_refused(source: list[Any], signed: _Signed) -> None:
    with pytest.raises(AwsRoleCredentialError, match="only a Bedrock model"):
        await litellm.acompletion(
            model="openai/gpt-5",
            messages=[{"role": "user", "content": "hi"}],
            api_key="sk-test",
            **{ROLE_REFERENCE: _ROLE.model_dump()},
        )
    assert source == []
