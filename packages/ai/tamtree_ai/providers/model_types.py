"""The litellm-free half of the model layer: the profile a call is made with,
the rules about which profiles may be called, and the readers of a provider's
billed figure.

Split out of `models.py` so that plugin discovery stays litellm-free.
The registry imports `tamtree_ai.nodes` and `tamtree_ai.providers.rerankers` to read
their manifests, and both need the profile shape at import time. Neither needs
a Router until a step actually runs. `models.py` re-exports everything here,
so its importers don't change; what needs litellm (the Router, the probe, the
hooks it installs) stays there. So does `TestConnectionResult`: the `/v1`
OpenAPI names its schema after the defining module, and only the probe uses it.

`build_router` below is a forwarder, not the Router factory: it imports
`models.py` on its first call, which is also what installs the hooks and drops
the host's provider environment before the first Router exists.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field
from tamtree_kernel.errors import TamtreeRunError

from tamtree_ai.providers.aws_role_credentials import ROLE_REFERENCE, AwsRoleReference

if TYPE_CHECKING:
    from litellm.router import Router

__all__ = [
    "BEDROCK_DEFAULT_REGION",
    "FAKE_PROVIDER",
    "FAKE_RESPONSE",
    "PROVIDER_FAILURE_CODES",
    "MissingCredentialError",
    "ModelProfile",
    "bedrock_call_params",
    "bedrock_region",
    "billed_cost",
    "billed_cost_of_response",
    "build_router",
    "is_role_backed",
    "missing_credential",
    "translating",
]

FAKE_PROVIDER = "fake"
FAKE_RESPONSE = "FakeModel reply"


class ModelProfile(BaseModel):
    """One `model_profiles` row as the model layer consumes it. The resolved
    plaintext API key (if the profile has a credential) is injected by the
    caller — this layer never touches the credential store."""

    id: str
    name: str
    provider: str
    model: str
    params: dict[str, Any] = Field(default_factory=dict)
    api_key: str | None = None
    # Resolved secret call-params injected by the caller (e.g. Bedrock SigV4
    # keys for an `aws_sigv4` credential). Merged into the LiteLLM call after
    # `params`; like `api_key`, this layer never reads the credential store.
    credential_params: dict[str, str] = Field(default_factory=dict)
    #: A Bedrock profile that signs in through an `aws_role` connection: the
    #: role to assume, never keys. Not secret, so not in `credential_params`.
    aws_role: AwsRoleReference | None = None
    is_default: bool = False
    #: What this profile is *for* — `chat` | `embedding` | `rerank`.
    #: Read at pick time and at probe time, never inside a call: LiteLLM decides
    #: what a model can actually do, and a profile mislabelled here must not stop
    #: working. Defaults to `chat`, which is what every earlier profile is.
    modality: str = "chat"


class MissingCredentialError(ValueError):
    """A profile that must bring its own credential has none stored. Raised
    before any call, so the provider is never reached at all."""


def missing_credential(profile: ModelProfile) -> str | None:
    """Why this profile may not be called, or `None` when it may.

    A Bedrock profile with no stored access key would have LiteLLM sign the
    request with the **host's** AWS credential chain (`AWS_*` env, shared
    profile, instance role) — so a workspace's model would run on, and bill,
    the operator's AWS account, and the provider error it got back named the
    operator's IAM identity. There is no fallback: a Bedrock profile calls with
    its workspace's own keys, or its workspace's own role, or not at all."""
    if profile.provider != "bedrock":
        return None
    if profile.aws_role is not None:
        return None
    creds = profile.credential_params
    if creds.get("aws_access_key_id") and creds.get("aws_secret_access_key"):
        return None
    return (
        f"{profile.name} has no AWS access key or AWS role. Choose an AWS role"
        " connection, or add your own AWS access key ID and secret access key, to use"
        " Bedrock. If it used an AWS role connection, that connection was deleted."
    )


#: Where a Bedrock profile with no region of its own calls. A fixed default,
#: not the host's `AWS_REGION`: the region is part of the workspace's model,
#: and a blank one must mean the same thing on every install.
BEDROCK_DEFAULT_REGION = "us-east-1"


def bedrock_region(profile: ModelProfile) -> str:
    """The profile's own region — the credential's, then the plaintext
    param's (the same precedence as the merge in `models.py`) — else the
    default."""
    return str(
        profile.credential_params.get("aws_region_name")
        or profile.params.get("aws_region_name")
        or BEDROCK_DEFAULT_REGION
    )


def bedrock_call_params(profile: ModelProfile) -> dict[str, Any]:
    """What a Bedrock call adds on top of the profile's stored credential, on
    every path to LiteLLM (the Router's deployments and the direct rerank).

    The region is the profile's own (`bedrock_region`). The session token is
    blank unless the profile stores one: LiteLLM fills a `None` token from
    `AWS_SESSION_TOKEN`, which belongs to the host (the object store may use
    it), and a host token on a workspace's long-term keys fails every call.
    An empty token is signed as none. Only the token: LiteLLM picks the role,
    profile and web-identity paths on `is not None`, so `""` there would
    select them.

    A role-backed profile carries its role reference, which the deployment hook
    swaps for keys on every call, and explicitly empty keys: a call the hook
    never saw is signed with nothing, so AWS refuses it, rather than with
    whatever LiteLLM finds on the host."""
    params: dict[str, Any] = {
        "aws_region_name": bedrock_region(profile),
        "aws_session_token": profile.credential_params.get("aws_session_token") or "",
    }
    if profile.aws_role is not None:
        params[ROLE_REFERENCE] = profile.aws_role.model_dump()
        params["aws_access_key_id"] = ""
        params["aws_secret_access_key"] = ""
        params["aws_session_token"] = ""
    return params


def is_role_backed(litellm_params: dict[str, Any]) -> bool:
    """Whether a deployment signs in through an AWS role: keys only on the
    async path, where the deployment hook runs."""
    return litellm_params.get(ROLE_REFERENCE) is not None


def build_router(profiles: list[ModelProfile]) -> "Router":
    """`models.build_router`, imported on the first call rather than at import.

    Resolved through the module on every call, so a test that patches
    `tamtree_ai.providers.models.build_router` is seen here too."""
    from tamtree_ai.providers import models

    return models.build_router(profiles)


#: The codes `models.provider_failure` raises — a model provider's answer,
#: as opposed to one of ours. A crew member's middleware names the member on
#: exactly these, so the reader knows whose profile to open.
PROVIDER_FAILURE_CODES = frozenset(
    {
        "resource.model_access_denied",
        "resource.model_not_found",
        "workflow.model_request_rejected",
        "transient.llm_provider",
    }
)


@contextmanager
def translating(profile: str, provider: str) -> Iterator[None]:
    """Raise `models.provider_failure` in place of a provider error from the body.

    Wrap every model call that can fail a run — and the iteration of a streamed
    one, which raises on iteration rather than on the call — so a provider's
    refusal reaches the run banner as its own sentence under a code that says
    whose move it is. `test_every_model_call_translates_provider_errors` fails
    on a call site left outside it. Lives here, not in `models.py`, so a node
    can wrap its calls without importing litellm; like `build_router`, it
    reaches `models.py` only when there is something to translate."""
    try:
        yield
    except Exception as error:
        from tamtree_ai.providers import models

        failure = models.provider_failure(error, profile=profile, provider=provider)
        if failure is None:
            raise
        raise failure from error


#: The OpenAI-shaped finish reason LiteLLM gives a reply a provider's safety
#: filter stopped: Anthropic's `refusal`, Gemini's `SAFETY`, OpenAI's own.
CONTENT_FILTER = "content_filter"


def content_filtered(profile: str) -> TamtreeRunError:
    """A reply the provider's safety filter stopped. Without this it arrived
    as an empty, completed turn: the agent answered nothing and nobody was
    told why. The author's prompt or profile to change, so `workflow`, the
    code a provider's own 400 for a filtered prompt already gets."""
    subject = f"model profile “{profile}”" if profile else "a model profile"
    return TamtreeRunError.of(
        "workflow.model_request_rejected",
        f"The provider's safety filter stopped the reply from {subject}. Rephrase"
        " the request or the agent's instructions, or use another model profile.",
        model_profile=profile or None,
    )


def billed_cost(value: Any) -> Decimal | None:
    """A provider's own cost figure as `Decimal`, or `None` if there isn't one.

    Via `str`, never `Decimal(float)`: the float carries binary noise that would
    land in the ledger as a false twentieth decimal place.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        cost = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return cost if cost.is_finite() and cost >= 0 else None


def billed_cost_of_response(response: Any) -> Decimal | None:
    """The billed figure on a **non-streaming** LiteLLM response.

    LiteLLM parks it in a hidden-params header rather than on `usage`, so the
    streaming and non-streaming shapes need two readers — the streaming one
    reads `usage.cost` off the final frame. Populated with no request changes
    of ours: litellm's OpenRouter adapter always sends `usage: {include: true}`
    and puts what comes back here.

    Public, and in the model layer rather than `nodes.py`, because the server's
    judge-style gateways need it too. Five of them (code generation, schema
    inference, skill generation, the eval judge and the guardrail judge) made a
    non-streaming call, read the token counts off the response, and ledgered
    with no cost — dropping a figure that was sitting on the same object and
    falling through to the estimated `catalog` rung for spend the provider had
    already told us the price of. They reach it by the same lazy
    `from tamtree_ai.providers.models import …` line they already use for `build_router`.
    """
    hidden = getattr(response, "_hidden_params", None) or {}
    headers = hidden.get("additional_headers") or {} if isinstance(hidden, dict) else {}
    if not isinstance(headers, dict):
        return None
    return billed_cost(headers.get("llm_provider-x-litellm-response-cost"))
