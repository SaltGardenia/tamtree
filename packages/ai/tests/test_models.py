"""The Router layer — `model_list` construction (name routing, key and
base-URL placement, fake-provider mock wiring) and the test-connection probe,
all through LiteLLM's `mock_response` so nothing touches the network."""

# `test_connection` / `TestConnectionResult` are aliased so pytest does not
# collect the imported names as tests.
import os
import re
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from litellm import exceptions as litellm_exceptions
from litellm.llms.bedrock.base_aws_llm import BaseAWSLLM
from tamtree_ai.providers.aws_role_credentials import AwsRoleCredentialError
from tamtree_ai.providers.models import (
    BEDROCK_DEFAULT_REGION,
    FAKE_PROVIDER,
    FAKE_RESPONSE,
    HOST_MODEL_ENV,
    MissingCredentialError,
    ModelProfile,
    _sanitize_error,
    build_router,
    forget_host_model_env,
    missing_credential,
    model_list,
    provider_failure,
    translating,
)
from tamtree_ai.providers.models import TestConnectionResult as ProbeResult
from tamtree_ai.providers.models import test_connection as probe_connection
from tamtree_ai.testing import provider_errors
from tamtree_kernel.errors import TamtreeRunError


def _profile(**overrides: object) -> ModelProfile:
    fields: dict[str, object] = {
        "id": "11111111-1111-1111-1111-111111111111",
        "name": "sonnet",
        "provider": "anthropic",
        "model": "claude-sonnet-5",
    }
    fields.update(overrides)
    return ModelProfile.model_validate(fields)


def test_model_list_routes_by_profile_name() -> None:
    entries = model_list([_profile(name="fast"), _profile(name="cheap")])
    assert [entry["model_name"] for entry in entries] == ["fast", "cheap"]
    # Two profiles may point at the same provider model.
    assert all(entry["litellm_params"]["model"] == "anthropic/claude-sonnet-5" for entry in entries)


def test_api_key_injected_and_stripped() -> None:
    [entry] = model_list([_profile(api_key="  sk-ant-secret \n")])
    assert entry["litellm_params"]["api_key"] == "sk-ant-secret"


def test_no_key_means_no_api_key_param() -> None:
    [entry] = model_list([_profile()])
    assert "api_key" not in entry["litellm_params"]


def test_base_url_params_become_api_base() -> None:
    for alias in ("base_url", "api_base"):
        [entry] = model_list(
            [
                _profile(
                    provider="ollama",
                    model="llama3.2",
                    params={alias: "http://localhost:11434", "temperature": 0.2},
                )
            ]
        )
        params = entry["litellm_params"]
        assert params["api_base"] == "http://localhost:11434"
        assert alias == "api_base" or "base_url" not in params
        assert params["temperature"] == 0.2  # sampling params ride along


def _openrouter_profile(**overrides: object) -> ModelProfile:
    fields: dict[str, object] = {
        "name": "router",
        "provider": "openrouter",
        "model": "anthropic/claude-sonnet-4.5",
    }
    fields.update(overrides)
    return _profile(**fields)


def test_openrouter_profile_needs_no_api_base() -> None:
    """A gateway LiteLLM knows natively: the two-slash model string is the
    whole configuration. LiteLLM defaults `api_base` to
    `https://openrouter.ai/api/v1` and honours the call-param `api_key` ahead
    of `litellm.openrouter_key` / `OPENROUTER_API_KEY`, so a blank Server
    address is correct — the UI posts `params: {}`."""
    [entry] = model_list([_openrouter_profile(api_key="sk-or-secret")])
    params = entry["litellm_params"]
    assert params["model"] == "openrouter/anthropic/claude-sonnet-4.5"
    assert params["api_key"] == "sk-or-secret"
    assert "api_base" not in params


def test_openrouter_provider_resolves_through_litellm() -> None:
    """The `vendor/model` id makes a two-slash string; pin that LiteLLM splits
    it at the *first* slash, so the provider is the gateway and the rest is
    the routed model id — not `openrouter/anthropic` plus `claude-sonnet-4.5`."""
    from litellm import get_llm_provider

    model, provider, _, _ = get_llm_provider("openrouter/anthropic/claude-sonnet-4.5")
    assert (model, provider) == ("anthropic/claude-sonnet-4.5", "openrouter")


def test_openrouter_profile_honours_a_base_url_override() -> None:
    """The UI cannot set this yet, but the API can — an OpenRouter-compatible
    proxy in front of the gateway. Pinned so the contract holds when the
    Server-address field ships for keyed providers."""
    [entry] = model_list(
        [_openrouter_profile(api_key="sk-or-secret", params={"base_url": "https://gw.example/v1"})]
    )
    params = entry["litellm_params"]
    assert params["api_base"] == "https://gw.example/v1"
    assert "base_url" not in params


def test_router_builds_for_an_openrouter_profile() -> None:
    """Router construction validates the provider (an unknown one raises
    here, before any call) — so this proves LiteLLM accepts the two-slash
    model string. No network: nothing is called."""
    router = build_router([_openrouter_profile(api_key="sk-or-secret")])
    [deployment] = router.model_list
    assert deployment["model_name"] == "router"
    assert deployment["litellm_params"]["model"] == "openrouter/anthropic/claude-sonnet-4.5"


def test_credential_params_merged_into_litellm_call() -> None:
    # Bedrock SigV4 keys ride in credential_params, injected per call with no
    # bearer api_key.
    [entry] = model_list(
        [
            _profile(
                provider="bedrock",
                model="us.anthropic.claude-sonnet-4-5-20250929-v1:0",
                credential_params={
                    "aws_access_key_id": "AKIA",
                    "aws_secret_access_key": "shhh",
                    "aws_region_name": "us-east-1",
                },
            )
        ]
    )
    params = entry["litellm_params"]
    assert params["aws_access_key_id"] == "AKIA"
    assert params["aws_secret_access_key"] == "shhh"
    assert params["aws_region_name"] == "us-east-1"
    assert "api_key" not in params  # SigV4, not a bearer key


def test_credential_params_win_over_plaintext_params() -> None:
    # A credential region overrides one set in plaintext params (merged after).
    [entry] = model_list(
        [
            _profile(
                provider="bedrock",
                model="m",
                params={"aws_region_name": "eu-west-1", "temperature": 0.3},
                credential_params={
                    "aws_access_key_id": "AKIA",
                    "aws_secret_access_key": "shhh",
                    "aws_region_name": "us-east-1",
                },
            )
        ]
    )
    params = entry["litellm_params"]
    assert params["aws_region_name"] == "us-east-1"  # credential wins
    assert params["temperature"] == 0.3  # unrelated params ride along


def test_fake_provider_gets_mock_response() -> None:
    [entry] = model_list([_profile(provider=FAKE_PROVIDER, model="fakemodel")])
    params = entry["litellm_params"]
    assert params["mock_response"] == FAKE_RESPONSE
    assert params["model"] == "openai/fakemodel"  # LiteLLM needs a real provider prefix
    assert params["api_key"] == "fake-key"


async def test_router_completion_via_fake_profile() -> None:
    router = build_router([_profile(name="dev", provider=FAKE_PROVIDER, model="fakemodel")])
    response = await router.acompletion(model="dev", messages=[{"role": "user", "content": "ping"}])
    assert response.choices[0].message.content == FAKE_RESPONSE


async def test_connection_ok_for_fake_profile() -> None:
    result = await probe_connection(_profile(provider=FAKE_PROVIDER, model="fakemodel"))
    assert result == ProbeResult(ok=True, message="connected", latency_ms=result.latency_ms)
    assert result.latency_ms >= 0


async def test_an_embedding_profile_is_probed_with_an_embedding_call() -> None:
    """Probing an embedding model with a chat completion is not a stricter
    test, it is the wrong one — it fails every time, with a provider message
    about chat that names nothing the user did wrong. The width it returns is
    the answer the chat probe never could give, and it is what makes the
    drift guard predictable."""
    calls: list[tuple[str, dict[str, object]]] = []

    class _Router:
        async def aembedding(self, **kwargs: object) -> object:
            calls.append(("aembedding", kwargs))
            return SimpleNamespace(data=[{"embedding": [0.1, 0.2, 0.3]}])

        async def acompletion(self, **kwargs: object) -> object:
            calls.append(("acompletion", kwargs))
            return SimpleNamespace()

    with patch("tamtree_ai.providers.models.build_router", return_value=_Router()):
        result = await probe_connection(_profile(modality="embedding"))
    assert result.ok and result.dim == 3
    assert [name for name, _ in calls] == ["aembedding"]


async def test_a_chat_profile_still_probes_with_a_completion() -> None:
    """And `rerank` deliberately joins it: `arerank` needs real documents to
    score, so a synthetic probe would be testing the fixture. The profile still
    has to reach the provider, which is what the probe is for."""
    for modality in ("chat", "rerank"):
        result = await probe_connection(
            _profile(provider=FAKE_PROVIDER, model="fakemodel", modality=modality)
        )
        assert result.ok, modality
        # No width to report, and `None` says that rather than claiming zero.
        assert result.dim is None, modality


async def test_connection_failure_is_a_result_not_an_exception() -> None:
    # An unknown provider fails inside LiteLLM before any network I/O.
    result = await probe_connection(_profile(provider="no-such-provider", model="nope"))
    assert result.ok is False
    assert result.message  # the provider's message surfaces to the UI


async def test_router_single_deployment_never_black_holes() -> None:
    """A single-deployment profile that keeps returning 429 must still
    reach the provider on every call — never a Router "No deployments
    available" black-hole (the cascade above can't fail over an availability
    error). `disable_cooldowns=True` in `build_router` pins this."""
    router = build_router(
        [
            _profile(
                name="p1",
                provider=FAKE_PROVIDER,
                model="fakemodel",
                params={"mock_response": "litellm.RateLimitError"},
            )
        ]
    )
    for _ in range(6):
        try:
            await router.acompletion(
                model="p1", messages=[{"role": "user", "content": "hi"}], max_tokens=1
            )
            raise AssertionError("expected the mock rate-limit error to surface")
        except Exception as error:  # pinning the surfaced error type
            message = str(error)
            assert "No deployments available" not in message
            assert "rate limit" in message.lower()


def test_sanitize_error_strips_endpoint_urls() -> None:
    """A provider error carrying the `api_base` URL must not leak it to
    the models UI — the URL is replaced, the human-readable text stays."""
    error = Exception(
        "AuthenticationError: invalid key calling https://api.secret.internal/v1/chat/completions"
    )
    message = _sanitize_error(error)
    assert "https://" not in message
    assert "secret.internal" not in message
    assert "[endpoint]" in message
    assert message.startswith("invalid key")  # the exception-class prefix is plumbing too


def test_sanitize_error_keeps_the_provider_sentence_and_masks_the_account() -> None:
    """The Bedrock error a tenant saw on Test connection: LiteLLM's wrapping and
    retry bookkeeping go, the account id in each ARN is masked, and the action
    and resource — what the IAM policy has to name — stay."""
    error = Exception(
        'litellm.APIConnectionError: BedrockException - {"Message":"User:'
        " arn:aws:iam::123456789012:user/tamtree-server is not authorized to perform:"
        " bedrock:InvokeModel on resource: arn:aws:bedrock:us-west-2:123456789012:"
        "inference-profile/us.anthropic.claude-haiku-4-5-20251001-v1:0 because no"
        ' identity-based policy allows the bedrock:InvokeModel action"}. Received Model'
        " Group=Bedrock_Haiku\nAvailable Model Group Fallbacks=None LiteLLM Retried: 2 times,"
        " LiteLLM Max Retries: 2"
    )
    message = _sanitize_error(error)
    assert "123456789012" not in message
    assert message.startswith("User: arn:aws:iam::[account]:user/tamtree-server is not")
    assert "bedrock:InvokeModel" in message
    assert "inference-profile/us.anthropic.claude-haiku-4-5-20251001-v1:0" in message
    for noise in ("litellm", "BedrockException", "Model Group", "Retried"):
        assert noise not in message


def test_sanitize_error_strips_litellm_wrapping_without_a_json_body() -> None:
    error = Exception(
        "litellm.AuthenticationError: AuthenticationError: OpenAIException - Incorrect API"
        " key provided. Received Model Group=gpt\nAvailable Model Group Fallbacks=None"
    )
    assert _sanitize_error(error) == "Incorrect API key provided."


# -- no fallback to the host's AWS identity ------------------------------------


def _keyless_bedrock() -> ModelProfile:
    return _profile(name="Bedrock_Haiku", provider="bedrock", model="us.anthropic.claude-haiku-4-5")


def test_bedrock_without_own_keys_is_refused_before_any_call() -> None:
    """Without a stored key pair LiteLLM would sign with the host's AWS
    credential chain — the operator's account. The Router refuses to build."""
    for credential_params in ({}, {"aws_access_key_id": "AKIA"}, {"aws_region_name": "us-east-1"}):
        profile = _keyless_bedrock().model_copy(update={"credential_params": credential_params})
        assert missing_credential(profile) is not None
        with pytest.raises(MissingCredentialError, match="no AWS access key"):
            build_router([profile])
    keyed = _keyless_bedrock().model_copy(
        update={"credential_params": {"aws_access_key_id": "AKIA", "aws_secret_access_key": "s"}}
    )
    assert missing_credential(keyed) is None
    assert missing_credential(_profile()) is None  # only Bedrock signs with the host chain


async def test_probe_of_a_keyless_bedrock_profile_names_the_fix_not_the_host() -> None:
    with patch("litellm.Router.acompletion", side_effect=AssertionError("must not be called")):
        result = await probe_connection(_keyless_bedrock())
    assert result.ok is False
    assert "no AWS access key" in result.message
    assert "arn:aws" not in result.message


# -- nothing a profile leaves blank is filled from the host ---------------------

_KEYS = {"aws_access_key_id": "AKIA", "aws_secret_access_key": "s"}


def test_bedrock_region_defaults_to_us_east_1_not_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AWS_REGION", "eu-west-3")
    monkeypatch.setenv("AWS_REGION_NAME", "eu-west-3")
    [blank] = model_list([_keyless_bedrock().model_copy(update={"credential_params": _KEYS})])
    assert blank["litellm_params"]["aws_region_name"] == BEDROCK_DEFAULT_REGION == "us-east-1"
    # The profile's own region still wins, credential ahead of plaintext param.
    [param] = model_list(
        [
            _profile(
                provider="bedrock",
                params={"aws_region_name": "ap-southeast-2"},
                credential_params=_KEYS,
            )
        ]
    )
    assert param["litellm_params"]["aws_region_name"] == "ap-southeast-2"
    [cred] = model_list(
        [
            _profile(
                provider="bedrock",
                params={"aws_region_name": "ap-southeast-2"},
                credential_params={**_KEYS, "aws_region_name": "eu-central-1"},
            )
        ]
    )
    assert cred["litellm_params"]["aws_region_name"] == "eu-central-1"
    # Other providers get no AWS region at all.
    assert "aws_region_name" not in model_list([_profile()])[0]["litellm_params"]


def test_host_model_env_is_dropped_and_aws_store_env_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("OPENAI_API_KEY", "AWS_BEARER_TOKEN_BEDROCK", "OLLAMA_API_BASE"):
        monkeypatch.setenv(name, "host-value")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "s3-key")  # the object store's, not a model's
    monkeypatch.setenv("AWS_REGION", "eu-west-3")
    dropped = forget_host_model_env()
    assert set(dropped) == {"OPENAI_API_KEY", "AWS_BEARER_TOKEN_BEDROCK", "OLLAMA_API_BASE"}
    assert not any(name in os.environ for name in HOST_MODEL_ENV)
    assert os.environ["AWS_ACCESS_KEY_ID"] == "s3-key"
    assert os.environ["AWS_REGION"] == "eu-west-3"
    assert forget_host_model_env() == []


#: LiteLLM's own AWS names. Each, set on the host, used to turn a workspace's
#: keyed Bedrock call into the host's (profile, role, web identity...).
_LITELLM_AWS_ENV = (
    "AWS_REGION_NAME",
    "AWS_SESSION_NAME",
    "AWS_PROFILE_NAME",
    "AWS_ROLE_NAME",
    "AWS_WEB_IDENTITY_TOKEN",
    "AWS_STS_ENDPOINT",
    "AWS_EXTERNAL_ID",
)


def test_bedrock_session_token_is_blank_unless_the_profile_has_one() -> None:
    [keyed] = model_list([_keyless_bedrock().model_copy(update={"credential_params": _KEYS})])
    assert keyed["litellm_params"]["aws_session_token"] == ""
    # Never `""` for the role, profile or web identity: LiteLLM tests those
    # `is not None`, so an empty string would select the host's path.
    for name in ("aws_role_name", "aws_profile_name", "aws_web_identity_token"):
        assert name not in keyed["litellm_params"]
    [stored] = model_list(
        [
            _keyless_bedrock().model_copy(
                update={"credential_params": {**_KEYS, "aws_session_token": "tok"}}
            )
        ]
    )
    assert stored["litellm_params"]["aws_session_token"] == "tok"
    assert "aws_session_token" not in model_list([_profile()])[0]["litellm_params"]


async def test_keyed_bedrock_call_signs_with_its_own_keys_whatever_the_host_sets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With every AWS name LiteLLM reads set on the host, a keyed profile still
    signs with its own key pair and no session token. Before, the host's web
    identity (or profile, or role) was assumed instead, and a host
    `AWS_SESSION_TOKEN` rode along on the workspace's keys."""
    for name in _LITELLM_AWS_ENV:
        monkeypatch.setenv(name, f"host-{name.lower()}")
    # A standard name the object store may use, so it stays in the environment.
    monkeypatch.setenv("AWS_SESSION_TOKEN", "host-session-token")
    assert set(_LITELLM_AWS_ENV) <= set(forget_host_model_env())
    assert os.environ["AWS_SESSION_TOKEN"] == "host-session-token"

    seen: dict[str, Any] = {}
    real_get_credentials = BaseAWSLLM.get_credentials

    def spy_credentials(self: BaseAWSLLM, *args: Any, **kwargs: Any) -> Any:
        seen["credentials"] = real_get_credentials(self, *args, **kwargs)
        return seen["credentials"]

    async def capture_post(self: object, url: str, *args: Any, **kwargs: Any) -> None:
        seen["headers"] = dict(kwargs.get("headers") or {})
        raise RuntimeError("captured")  # no network

    router = build_router([_keyless_bedrock().model_copy(update={"credential_params": _KEYS})])
    with (
        patch.object(BaseAWSLLM, "get_credentials", spy_credentials),
        patch("litellm.llms.custom_httpx.http_handler.AsyncHTTPHandler.post", capture_post),
        pytest.raises(Exception),  # noqa: B017 - the captured post's error, wrapped by LiteLLM
    ):
        await router.acompletion(
            model="Bedrock_Haiku", messages=[{"role": "user", "content": "hi"}], num_retries=0
        )
    credentials = seen["credentials"]
    assert (credentials.access_key, credentials.secret_key) == ("AKIA", "s")
    assert not credentials.token
    headers = {name.lower() for name in seen["headers"]}
    assert "authorization" in headers
    assert "x-amz-security-token" not in headers


# -- provider errors reach the run as their own sentence (provider_failure) ----

_INCIDENT_SENTENCE = "Model access is denied due to IAM user or service role is not authorized"
_ACCOUNT_RE = re.compile(r"(?<!\d)\d{12}(?!\d)")


@pytest.mark.parametrize(
    ("raise_it", "code"),
    [
        (provider_errors.bedrock_marketplace_denial, "resource.model_access_denied"),
        (provider_errors.invalid_api_key, "resource.model_access_denied"),
        (provider_errors.model_not_found, "resource.model_not_found"),
        (provider_errors.context_window_exceeded, "workflow.model_request_rejected"),
        (provider_errors.rate_limited, "transient.llm_provider"),
    ],
)
def test_provider_failure_codes_each_kind_of_refusal(
    raise_it: Callable[[], Exception], code: str
) -> None:
    failure = provider_failure(raise_it(), profile="Bedrock_Haiku", provider="bedrock")
    assert failure is not None
    assert failure.error.code == code
    assert failure.error.message.startswith(
        "Amazon Bedrock refused model profile “Bedrock_Haiku”: "
    )
    assert "https://" not in failure.error.message
    assert "[endpoint]" not in failure.error.message  # the sentence never carried one
    assert not _ACCOUNT_RE.search(failure.error.message)


def test_provider_failure_reads_the_incident_403_through_litellms_500() -> None:
    """The run that prompted this: LiteLLM files a Bedrock 403 under
    `APIConnectionError` (status 500), so only the innermost HTTP response
    says what happened. Read from the outside it is a network blip; read from
    the inside it is a denial the workspace has to fix."""
    error = provider_errors.bedrock_marketplace_denial()
    assert getattr(error, "status_code", None) == 500  # what the outside claims
    failure = provider_failure(error, profile="Bedrock_Haiku", provider="bedrock")
    assert failure is not None
    assert failure.error.code == "resource.model_access_denied"
    assert failure.error.category == "resource"
    assert failure.error.retryable is False
    assert failure.error.model_profile == "Bedrock_Haiku"  # The banner's link
    assert _INCIDENT_SENTENCE in failure.error.message
    assert "try again after 5 minutes" in failure.error.message
    for noise in ("litellm", "BedrockException", "Model Group", "Retried"):
        assert noise not in failure.error.message


def test_provider_failure_uses_body_markers_when_no_status_survives() -> None:
    """An `APIConnectionError` with nothing under it has only its words."""
    error = litellm_exceptions.APIConnectionError(
        message='BedrockException - {"Message":"User: arn:aws:iam::123456789012:user/x is'
        ' not authorized to perform: bedrock:InvokeModel"}',
        llm_provider="bedrock",
        model="Bedrock_Haiku",
    )
    failure = provider_failure(error, profile="Bedrock_Haiku", provider="bedrock")
    assert failure is not None
    assert failure.error.code == "resource.model_access_denied"
    assert "arn:aws:iam::[account]:user/x" in failure.error.message
    assert not _ACCOUNT_RE.search(failure.error.message)


def test_provider_failure_masks_a_bare_account_id() -> None:
    error = litellm_exceptions.PermissionDeniedError(
        message="BedrockException - account 123456789012 has no access to this model",
        llm_provider="bedrock",
        model="Bedrock_Haiku",
        response=httpx.Response(403, request=httpx.Request("POST", "https://x.invalid")),
    )
    failure = provider_failure(error, profile="Bedrock_Haiku", provider="bedrock")
    assert failure is not None
    assert "account [account] has no access" in failure.error.message


def test_provider_failure_names_an_unknown_provider_as_stored() -> None:
    failure = provider_failure(
        provider_errors.invalid_api_key(), profile="mine", provider="someprovider"
    )
    assert failure is not None
    assert failure.error.message.startswith("someprovider refused model profile “mine”: ")


@pytest.mark.parametrize(
    "error",
    [
        ValueError("reply is not valid JSON"),
        MissingCredentialError("this Bedrock profile has no AWS key of its own"),
        AwsRoleCredentialError("this Bedrock call has no region to assume its role in"),
        httpx.HTTPStatusError(
            "403",
            request=httpx.Request("GET", "https://x.invalid"),
            response=httpx.Response(403, request=httpx.Request("GET", "https://x.invalid")),
        ),
    ],
)
def test_provider_failure_leaves_everything_else_alone(error: Exception) -> None:
    """Our own exceptions, the credential refusals that already say what they
    mean, and an HTTP error that never went through LiteLLM classify as before."""
    assert provider_failure(error, profile="p", provider="bedrock") is None


def test_provider_failure_leaves_an_already_classified_error_alone() -> None:
    deliberate = TamtreeRunError.of("workflow.cost_limit", "over budget")
    deliberate.__cause__ = provider_errors.rate_limited()
    assert provider_failure(deliberate, profile="p", provider="openrouter") is None


def test_translating_raises_the_coded_failure_from_the_original() -> None:
    original = provider_errors.bedrock_marketplace_denial()
    with pytest.raises(TamtreeRunError) as raised, translating("Bedrock_Haiku", "bedrock"):
        raise original
    assert raised.value.error.code == "resource.model_access_denied"
    assert raised.value.__cause__ is original  # the report keeps the whole chain
    with pytest.raises(ValueError, match="ours"), translating("Bedrock_Haiku", "bedrock"):
        raise ValueError("ours")


# -- LiteLLM does not retry a refusal -------------------------------------


async def test_router_calls_a_denied_profile_once() -> None:
    """The incident's 403 went out three times (`LiteLLM Retried: 2 times`):
    the same answer, three times the wait. A refusal is now final."""
    router = build_router([_profile(name="Bedrock_Haiku", provider=FAKE_PROVIDER, model="m")])
    calls = 0

    async def denied(**_: Any) -> Any:
        nonlocal calls
        calls += 1
        raise provider_errors.bedrock_marketplace_denial()

    with patch("litellm.acompletion", denied), pytest.raises(Exception, match="Model access"):
        await router.acompletion(
            model="Bedrock_Haiku", messages=[{"role": "user", "content": "hi"}], num_retries=2
        )
    assert calls == 1


def test_router_still_leaves_a_rate_limit_to_litellms_retries() -> None:
    router = build_router([_profile(name="p1", provider=FAKE_PROVIDER, model="m")])
    one = [{"model_name": "p1"}]
    assert router.should_retry_this_error(
        provider_errors.rate_limited(), healthy_deployments=one, all_deployments=one
    )
    with pytest.raises(litellm_exceptions.NotFoundError):
        router.should_retry_this_error(
            provider_errors.model_not_found(), healthy_deployments=one, all_deployments=one
        )
