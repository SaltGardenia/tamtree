"""Model layer: the LiteLLM Router built from `model_profiles`
rows, plus the test-connection probe behind the models UI.

The profile shape and the litellm-free rules live in `model_types.py`
and are re-exported here, so plugin discovery can read them without litellm.

This module deliberately imports **only** LiteLLM — no langchain — so the
server can import it for the models API without dragging the harness stack
into its import graph (rule 3 forbids langchain outside `packages/ai`;
the `BaseChatModel` adapter lives in `providers.py`).

Profiles route by **name**: `router.acompletion(model=profile.name, …)`.
The reserved provider ``fake`` (the dev profile seeded by
`tamtree seed --dev`) is wired with a LiteLLM ``mock_response``, so it flows
through the exact same Router path with no key and no network.
"""

import functools
import json
import logging
import os
import re
import time
from typing import Any

import httpx
from litellm import exceptions as litellm_exceptions
from litellm.router import Router
from pydantic import BaseModel
from tamtree_kernel.errors import TamtreeRunError, exception_chain
from tamtree_kernel.pricing import snapshot_catalog

from tamtree_ai.providers.aws_role_credentials import AwsRoleCredentialError
from tamtree_ai.providers.aws_role_credentials import install as install_aws_role_credentials
from tamtree_ai.providers.model_types import (
    BEDROCK_DEFAULT_REGION,
    FAKE_PROVIDER,
    FAKE_RESPONSE,
    MissingCredentialError,
    ModelProfile,
    bedrock_call_params,
    bedrock_region,
    billed_cost,
    billed_cost_of_response,
    is_role_backed,
    missing_credential,
    translating,
)
from tamtree_ai.providers.openrouter_cost import install as install_openrouter_cost_capture

logger = logging.getLogger(__name__)

# Before `build_router` below can run — which is to say before any `Router`
# exists in this process, since this module is the only place one is built.
# `Router.__init__` registers every routed model into the process-global
# `litellm.model_cost` at zero rates, which silently turned the pricing
# ladder's catalog rung into a $0 answer labelled `catalog`. The rung reads a
# copy taken here instead; see `tamtree_kernel.pricing.snapshot_catalog`.
snapshot_catalog()

# The other half of the same defect, at the other end of the call: OpenRouter
# returns what it charged, and LiteLLM drops that figure from every *streamed*
# response before a caller can read it, leaving the estimated catalog rung to
# price traffic the provider had already priced. Installed here, beside the
# snapshot, because both compensate for LiteLLM and both must be in place
# before a call is made.
install_openrouter_cost_capture()

# A role-backed Bedrock profile carries a role reference, not keys; this hook
# swaps it for fresh keys on every call (`aws_role_credentials`). Before any
# call, for the same reason as the two above.
install_aws_role_credentials()

#: The environment LiteLLM reads when a call leaves a setting blank — keys,
#: endpoints and identities that belong to whoever runs this process, not to
#: the workspace whose model is being called. Nothing else in Tamtree reads
#: them. `AWS_*` credentials and `AWS_REGION` are not here: the object store
#: and Cloud Function roles use them, and every Bedrock call passes its own
#: keys and region explicitly (`missing_credential`, `BEDROCK_DEFAULT_REGION`).
#: The one standard name a Bedrock call could still inherit, `AWS_SESSION_TOKEN`,
#: is blanked per call instead (`bedrock_call_params`).
HOST_MODEL_ENV = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_API_BASE",
    "ANTHROPIC_BASE_URL",
    "OPENAI_API_KEY",
    "OPENAI_API_BASE",
    "OPENAI_BASE_URL",
    "OPENAI_ORGANIZATION",
    "OPENAI_PROJECT",
    "OPENAI_LIKE_API_KEY",
    "OPENAI_LIKE_API_BASE",
    "OPENROUTER_API_KEY",
    "OPENROUTER_API_BASE",
    "OR_API_KEY",
    "OLLAMA_API_KEY",
    "OLLAMA_API_BASE",
    # Sent as a bearer header *instead of* the profile's SigV4 keys.
    "AWS_BEARER_TOKEN_BEDROCK",
    "AWS_BEDROCK_RUNTIME_ENDPOINT",
    # LiteLLM's own names, read by neither botocore nor boto3. Any one of them
    # turns a workspace's keyed call into the host's: a profile, a role to
    # assume, a web identity, or an STS endpoint and external ID to assume with.
    "AWS_REGION_NAME",
    "AWS_SESSION_NAME",
    "AWS_PROFILE_NAME",
    "AWS_ROLE_NAME",
    "AWS_WEB_IDENTITY_TOKEN",
    "AWS_STS_ENDPOINT",
    "AWS_EXTERNAL_ID",
)


def forget_host_model_env() -> list[str]:
    """Drop `HOST_MODEL_ENV` from this process, so a profile's blank setting
    can never be filled from the host's environment. Returns what it dropped
    — the operator's log line, never the values."""
    dropped = [name for name in HOST_MODEL_ENV if os.environ.pop(name, None) is not None]
    if dropped:
        logger.warning(
            "ignoring model-provider settings in the environment (%s): a model "
            "profile carries its own key and address, never the host's",
            ", ".join(dropped),
        )
    return dropped


# Before any Router exists, for the same reason as the two above.
forget_host_model_env()

__all__ = [
    "BEDROCK_DEFAULT_REGION",
    "FAKE_PROVIDER",
    "FAKE_RESPONSE",
    "HOST_MODEL_ENV",
    "MissingCredentialError",
    "ModelProfile",
    "TestConnectionResult",
    "bedrock_call_params",
    "bedrock_region",
    "billed_cost",
    "billed_cost_of_response",
    "build_router",
    "context_window",
    "forget_host_model_env",
    "is_role_backed",
    "missing_credential",
    "provider_failure",
    "provider_sentence",
    "test_connection",
    "translating",
]


class TestConnectionResult(BaseModel):
    ok: bool
    message: str
    latency_ms: int
    #: Vector width, from an embedding probe only. `None` for a chat or
    #: rerank profile, where the question has no answer — distinct from 0, which
    #: would claim the model returned an empty vector.
    dim: int | None = None


def context_window(profile: dict[str, Any] | ModelProfile) -> int | None:
    """How many input tokens the profile's model takes.

    `params["context_window"]` wins, so a workspace can state it for a model
    LiteLLM does not know (a self-hosted one, a new release); otherwise
    LiteLLM's model catalogue, which is bundled and needs no network. `None`
    when neither knows — the caller picks a conservative default.
    """
    resolved = (
        profile if isinstance(profile, ModelProfile) else ModelProfile.model_validate(profile)
    )
    stated = resolved.params.get("context_window")
    if isinstance(stated, int) and not isinstance(stated, bool) and stated > 0:
        return stated
    return _catalogue_window(resolved.provider, resolved.model)


@functools.lru_cache(maxsize=256)
def _catalogue_window(provider: str, model: str) -> int | None:
    """LiteLLM's catalogue entry, once per model: the lookup is cheap, but an
    unknown model makes LiteLLM print its provider list every time."""
    import litellm

    for name in (f"{provider}/{model}", model):
        try:
            info = litellm.get_model_info(name)
        except Exception:
            continue
        window = info.get("max_input_tokens") or info.get("max_tokens")
        if isinstance(window, int) and window > 0:
            return window
    return None


# Profile params that are routing configuration, not sampling parameters.
_BASE_URL_KEYS = ("base_url", "api_base")


def _litellm_params(profile: ModelProfile) -> dict[str, Any]:
    if (reason := missing_credential(profile)) is not None:
        raise MissingCredentialError(reason)
    params = dict(profile.params)
    api_base = None
    for key in _BASE_URL_KEYS:
        api_base = params.pop(key, api_base)
    litellm_params: dict[str, Any] = {
        "model": f"{profile.provider}/{profile.model}",
        **params,
        # Credential params (e.g. Bedrock SigV4 keys) win on key collision —
        # a stored `aws_region_name` overrides one in plaintext `params`.
        **profile.credential_params,
    }
    if api_base is not None:
        litellm_params["api_base"] = api_base
    if profile.api_key is not None:
        litellm_params["api_key"] = api_key_str(profile.api_key)
    if profile.provider == "bedrock":
        litellm_params.update(bedrock_call_params(profile))
    if profile.provider == FAKE_PROVIDER:
        # Same Router path, zero network: LiteLLM short-circuits the call.
        # A profile param `mock_response` scripts the reply (structured
        # nodes + FakeModel scripting); the default is the fixed string.
        litellm_params["model"] = f"openai/{profile.model}"
        litellm_params.setdefault("mock_response", FAKE_RESPONSE)
        litellm_params.setdefault("api_key", "fake-key")
    return litellm_params


def api_key_str(key: str) -> str:
    return key.strip()


def model_list(profiles: list[ModelProfile]) -> list[dict[str, Any]]:
    """The LiteLLM Router `model_list` for a set of profiles (routed by
    profile name, so two profiles may point at the same provider model with
    different keys or params)."""
    return [
        {"model_name": profile.name, "litellm_params": _litellm_params(profile)}
        for profile in profiles
    ]


def build_router(profiles: list[ModelProfile]) -> Router:
    """The only place a Router is constructed.: routing and
    fallover are rebuilt OUTSIDE LiteLLM (the `CascadingChatModel` fails over
    across profiles, `cascade.py`), so LiteLLM's own per-deployment cooldown
    adds no value here and could black-hole a single-deployment profile after
    a 429 burst (a cooled-down lone deployment surfaces as "no
    deployments available", which the cascade can't fail over). `Router`
    already skips cooldown when a model-group has one deployment at the pinned
    1.91.0 (pinned by `test_router_single_deployment_never_black_holes`);
    `disable_cooldowns=True` makes that guarantee explicit and bump-proof —
    every call reaches the provider, and the cascade decides fallover."""
    return _Router(model_list=model_list(profiles), disable_cooldowns=True)


class _Router(Router):
    """A `Router` that does not retry a refusal.

    LiteLLM retried the incident's Bedrock 403 twice: it files that denial
    under `APIConnectionError` (status 500), which its own check reads as
    retryable, so one answer that could not change cost three calls and three
    times the wait. `RetryPolicy` cannot help — it matches by class, so it
    never sees a 403 wearing that class, and setting one skips LiteLLM's own
    check altogether. This asks `provider_failure` instead, the same reading
    the run banner gets, and leaves everything it does not call final
    (throttling, 5xx, timeouts) to LiteLLM."""

    def should_retry_this_error(self, error: Exception, *args: Any, **kwargs: Any) -> Any:
        failure = provider_failure(error, profile="", provider="")
        if failure is not None and not failure.error.retryable:
            raise error
        return super().should_retry_this_error(error, *args, **kwargs)


_URL_RE = re.compile(r"https?://\S+")
#: The provider's own sentence inside a JSON error body (`"Message"` is AWS's
#: spelling, `"message"` everyone else's).
_PROVIDER_MESSAGE_RE = re.compile(r'"[Mm]essage"\s*:\s*"((?:[^"\\]|\\.)*)"')
#: LiteLLM's wrapping: `litellm.APIConnectionError: BedrockException - …`.
_LITELLM_PREFIX_RE = re.compile(r"^(?:litellm\.\w+:\s*|\w+Error:\s*|\w+Exception\s*-\s*)+")
#: …and its router bookkeeping after the provider's text.
_LITELLM_SUFFIX_RE = re.compile(
    r"\s*(?:Received Model Group=|Available Model Group Fallbacks=|LiteLLM Retried:).*$",
    re.DOTALL,
)
#: The account field of an AWS ARN (`arn:aws:iam::123456789012:user/x`).
_ARN_ACCOUNT_RE = re.compile(r"\b(arn:aws[\w-]*:[\w-]*:[\w-]*:)\d{12}(?=:)")
#: …and an AWS account id standing on its own ("account 123456789012").
_BARE_ACCOUNT_RE = re.compile(r"(?<![\w.-])\d{12}(?![\w.-])")
#: A provider sentence is shown on a banner, not a log; one this long is a
#: dump, and the cut keeps the part that says what happened.
_MAX_SENTENCE_CHARS = 600


def provider_sentence(error: Exception) -> str:
    """A provider error is shown to the workspace — on the models UI and
    on a failed run's banner — so it keeps the provider's human-readable
    sentence and drops the plumbing: the request URL (`api_base`), LiteLLM's
    exception wrapping and retry bookkeeping, and any AWS account id. The
    resource and action stay: they are what the user's IAM policy has to name."""
    text = str(error)
    match = _PROVIDER_MESSAGE_RE.search(text)
    if match is not None:
        try:
            text = json.loads(f'"{match.group(1)}"')
        except ValueError:
            text = match.group(1)
    else:
        text = _LITELLM_SUFFIX_RE.sub("", _LITELLM_PREFIX_RE.sub("", text.strip()))
    text = _ARN_ACCOUNT_RE.sub(r"\1[account]", _URL_RE.sub("[endpoint]", text))
    text = _BARE_ACCOUNT_RE.sub("[account]", text)
    # Collapse the whitespace an excised URL can leave behind.
    text = re.sub(r"\s{2,}", " ", text).strip()
    if len(text) > _MAX_SENTENCE_CHARS:
        text = text[: _MAX_SENTENCE_CHARS - 1].rstrip() + "…"
    return text or type(error).__name__


#: The name "Test connection" has always called it by.
_sanitize_error = provider_sentence

#: How a stored provider reads in a sentence; anything else reads as stored.
#: Mirrors the frontend's `model-providers.ts` labels, in prose form.
_PROVIDER_NAMES = {
    "anthropic": "Anthropic",
    "bedrock": "Amazon Bedrock",
    "ollama": "Ollama",
    "openai": "OpenAI",
    "openrouter": "OpenRouter",
}

#: Statuses a provider sends when the request itself is the problem: the
#: context window, a content filter, a param the model does not take.
_REJECTED_STATUSES = frozenset({400, 413, 422})
#: Statuses where the provider was busy or away and asking again can work.
_TRANSIENT_STATUSES = frozenset({408, 429})

#: Body markers that break a tie when the status says nothing (missing, or
#: the 500 LiteLLM stamps on everything it files as `APIConnectionError`).
#: Short on purpose: they exist for that wrapping, which the incident hit.
_ACCESS_DENIED_MARKERS = (
    "accessdenied",
    "access denied",
    "access is denied",
    "not authorized",
    "invalid api key",
    "incorrect api key",
)
_NOT_FOUND_MARKERS = (
    "model identifier is invalid",
    "model not found",
    "no such model",
    "does not exist",
)


#: Our own refusals, raised before or instead of a provider call. Their
#: sentences were written for the reader already.
_OWN_REFUSALS = (MissingCredentialError, AwsRoleCredentialError)


def _status_code(chain: list[BaseException]) -> int | None:
    """The provider's HTTP status, read from the inside out.

    The innermost HTTP response is the only one that cannot lie: LiteLLM
    files a Bedrock 403 as `APIConnectionError`, whose `status_code` is a
    constant 500 whatever the provider said, so that class's figure is never
    taken."""
    for link in reversed(chain):
        if isinstance(link, httpx.HTTPStatusError):
            return link.response.status_code
    for link in reversed(chain):
        if isinstance(link, litellm_exceptions.APIConnectionError):
            continue
        status = getattr(link, "status_code", None)
        if isinstance(status, int):
            return status
    return None


def _code_for_status(status: int) -> str | None:
    # 402 is a provider out of credits (OpenRouter): not transient — asking
    # again cannot top the account up — and the workspace's move.
    if status in (401, 402, 403):
        return "resource.model_access_denied"
    if status == 404:
        return "resource.model_not_found"
    if status in _REJECTED_STATUSES:
        return "workflow.model_request_rejected"
    if status in _TRANSIENT_STATUSES or status >= 500:
        return "transient.llm_provider"
    return None


def _code_for_class(error: BaseException) -> str | None:
    """The last resort, when no link carries a status at all."""
    if isinstance(
        error, litellm_exceptions.AuthenticationError | litellm_exceptions.PermissionDeniedError
    ):
        return "resource.model_access_denied"
    if isinstance(error, litellm_exceptions.NotFoundError):
        return "resource.model_not_found"
    if isinstance(error, litellm_exceptions.BadRequestError):  # context window, content policy
        return "workflow.model_request_rejected"
    if isinstance(
        error,
        litellm_exceptions.RateLimitError
        | litellm_exceptions.Timeout
        | litellm_exceptions.ServiceUnavailableError
        | litellm_exceptions.InternalServerError,
    ):
        return "transient.llm_provider"
    return None


def _code_for_body(sentence: str) -> str | None:
    lowered = sentence.lower()
    if any(marker in lowered for marker in _ACCESS_DENIED_MARKERS):
        return "resource.model_access_denied"
    if any(marker in lowered for marker in _NOT_FOUND_MARKERS):
        return "resource.model_not_found"
    return None


def provider_failure(error: Exception, *, profile: str, provider: str) -> TamtreeRunError | None:
    """The coded, tenant-readable failure for a provider error, or None to leave it alone.

    A provider refusing a call — a bad key, an IAM or Marketplace denial, a
    model the account cannot use, a prompt too long — is the workspace's to
    fix, and the provider's own sentence says how. Left alone it reaches the
    kernel's classifier as an `httpx` error it has no reading for, and the
    banner apologises for a platform fault (`platform.unexpected`) while
    hiding the one sentence that names the fix. The kernel cannot do this
    itself: it never imports LiteLLM, so the translation happens here,
    at the model boundary, and the classifier lets the `TamtreeRunError` win.

    Anything that is not a provider error comes back `None` — our own
    exceptions, and the credential refusals that already say what they mean
    (`MissingCredentialError`, `AwsRoleCredentialError`) — so it classifies
    exactly as before."""
    chain = exception_chain(error)
    if any(isinstance(link, (TamtreeRunError, *_OWN_REFUSALS)) for link in chain):
        return None
    if not any(type(link).__module__.split(".", 1)[0] in ("litellm", "openai") for link in chain):
        return None
    sentence = provider_sentence(error)
    status = _status_code(chain)
    code = _code_for_status(status) if status is not None else _code_for_class(error)
    if status is None or status == 500:
        code = _code_for_body(sentence) or code
    if code is None:
        return None
    name = _PROVIDER_NAMES.get(provider, provider) or "The model provider"
    subject = f"model profile “{profile}”" if profile else "a model profile"
    return TamtreeRunError.of(
        code, f"{name} refused {subject}: {sentence}", model_profile=profile or None
    )


async def test_connection(profile: ModelProfile) -> TestConnectionResult:
    """The models-UI "Test connection" probe, in the shape the profile claims.

    A chat completion for a chat (or rerank) profile; **one embedding call for
    an embedding profile**. Probing an embedding model with a completion
    is not a stricter test, it is the wrong test: it fails every time, with a
    provider message about chat that names nothing the user did wrong. The
    embedding probe also answers the question the chat probe never could — the
    vector width — which is what makes the drift guard predictable rather
    than a surprise at the next re-index.

    `rerank` stays on the completion probe deliberately: `arerank` needs real
    documents to score, so a synthetic probe would be testing the fixture. The
    profile still has to reach the provider, which is what the probe is for.

    Failures come back as a result, not an exception — the UI shows the
    provider's message in plain language (URLs stripped)."""
    started = time.monotonic()
    dim: int | None = None
    try:
        # Router construction validates the provider — an unknown provider
        # fails here, before any call, and must surface as a result too.
        router = build_router([profile])
        if profile.modality == "embedding":
            response = await router.aembedding(model=profile.name, input=["ping"])
            vectors = [row["embedding"] for row in response.data]
            dim = len(vectors[0]) if vectors else 0
        else:
            await router.acompletion(
                model=profile.name,
                messages=[{"role": "user", "content": "ping"}],
                max_tokens=1,
            )
    except Exception as error:  # provider errors are the expected failure mode
        latency_ms = int((time.monotonic() - started) * 1000)
        return TestConnectionResult(
            ok=False, message=provider_sentence(error), latency_ms=latency_ms
        )
    latency_ms = int((time.monotonic() - started) * 1000)
    return TestConnectionResult(ok=True, message="connected", latency_ms=latency_ms, dim=dim)
