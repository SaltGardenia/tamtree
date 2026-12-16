"""Keys for a role-backed Bedrock model, fetched on every call.

A Bedrock model may reach the customer's account through an `aws_role`
connection instead of stored access keys. Tamtree assumes that role with the
connection's External ID; it never signs a Bedrock call with its own identity,
and never falls back to it.

The keys an AssumeRole returns last 15 minutes, and a resolved profile can be
held far longer than that: an agent segment builds one chat model for the whole
segment, an ingestion holds one profile for the whole job, and a node's
`timeout_s` has no upper bound. LiteLLM fixes a deployment's params when the
Router is built, so keys resolved up front would expire mid-run. Instead the
profile carries only the non-secret role reference (`tamtree_aws_role` in its
LiteLLM params), and this module's deployment hook swaps it for keys on every
async call, after LiteLLM has picked the deployment and before it signs. The
source's own cache makes that one AssumeRole per role per ~12 minutes.

Where the keys come from is registered, not imported: the server registers a
source that calls `tamtree_nodes`' `aws_credentials_for`, which `tamtree_ai`
may not import. With no source registered, a role-backed call is refused.

It fails closed. A role-backed deployment also carries empty keys, so a call
this hook never saw is signed with nothing and AWS refuses it; and the hook
refuses any Bedrock call that has neither keys nor a role reference. LiteLLM's
*sync* path runs no deployment hook, so a role-backed profile is async-only
(`TamtreeChatModel` refuses it there).

The one LiteLLM call that skips the Router — the direct `arerank` — runs no
deployment hook either, so it calls `apply_aws_role_keys` itself: the hook's
own body, so the two paths cannot drift.
"""

import functools
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel, ConfigDict
from tamtree_plugin_sdk import AwsCredentials

__all__ = [
    "ROLE_REFERENCE",
    "AwsRoleCredentialError",
    "AwsRoleReference",
    "AwsRoleSource",
    "apply_aws_role_keys",
    "install",
    "register_aws_role_source",
]

#: The LiteLLM param a role-backed deployment carries in place of keys. Popped
#: by the hook, so it never reaches a provider.
ROLE_REFERENCE = "tamtree_aws_role"


class AwsRoleReference(BaseModel):
    """Which role a model assumes: its `aws_role` connection, the role, and
    the External ID Tamtree generated for it. None of it is secret (AWS treats
    the External ID as a guard against a confused deputy, not a password)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    connection_id: str
    role_arn: str
    external_id: str


#: Keys for one role in one region. Raises what the identity layer raises
#: (`IdentityUnavailable`, `FunctionTrustError`, a transient STS error); the
#: hook lets it through for the caller to classify.
AwsRoleSource = Callable[[AwsRoleReference, str], Awaitable[AwsCredentials]]


class AwsRoleCredentialError(RuntimeError):
    """A Bedrock call this hook would not let through: no keys and no role, or
    a role with nowhere to get keys from."""


_source: AwsRoleSource | None = None


def register_aws_role_source(source: AwsRoleSource | None) -> None:
    """Where role-backed calls get their keys, for this process. The server
    registers one at api and worker startup; `None` removes it."""
    global _source
    _source = source


def _is_bedrock(kwargs: dict[str, Any]) -> bool:
    model = kwargs.get("model")
    return kwargs.get("custom_llm_provider") == "bedrock" or (
        isinstance(model, str) and model.startswith("bedrock/")
    )


async def apply_aws_role_keys(kwargs: dict[str, Any]) -> dict[str, Any] | None:
    """Swap a call's role reference for keys, in place, and return the kwargs;
    `None` when the call carries no reference and needs nothing. Refuses a
    Bedrock call with neither keys nor a role, and a role on anything else."""
    raw = kwargs.pop(ROLE_REFERENCE, None)
    if raw is None:
        if _is_bedrock(kwargs) and not (
            kwargs.get("aws_access_key_id") and kwargs.get("aws_secret_access_key")
        ):
            raise AwsRoleCredentialError(
                "this Bedrock call has neither access keys nor an AWS role, so Tamtree"
                " will not sign it"
            )
        return None
    if not _is_bedrock(kwargs):
        # AWS keys go to AWS only; the model API never pairs a role with
        # another provider, so this is a bug, not a setting.
        raise AwsRoleCredentialError("only a Bedrock model can sign in through an AWS role")
    if _source is None:
        raise AwsRoleCredentialError(
            "this Bedrock model signs in through an AWS role, but nothing in this"
            " process can assume one"
        )
    reference = AwsRoleReference.model_validate(raw)
    region = kwargs.get("aws_region_name")
    if not region:
        raise AwsRoleCredentialError("this Bedrock call has no region to assume its role in")
    keys = await _source(reference, str(region))
    kwargs["aws_access_key_id"] = keys.access_key_id
    kwargs["aws_secret_access_key"] = keys.secret_access_key
    kwargs["aws_session_token"] = keys.session_token or ""
    return kwargs


@functools.cache
def _hook_class() -> type:
    """The hook, defined on first use: its base class is litellm's, and this
    module is imported by the litellm-free `model_types.py` (MO9)."""
    from litellm.integrations.custom_logger import CustomLogger

    class _AwsRoleCredentialHook(CustomLogger):
        async def async_pre_call_deployment_hook(
            self, kwargs: dict[str, Any], call_type: Any
        ) -> dict[str, Any] | None:
            return await apply_aws_role_keys(kwargs)

    return _AwsRoleCredentialHook


def install() -> None:
    """Append the hook to `litellm.callbacks`, beside whatever is there (never
    replacing it). Idempotent, and called at `models.py` import so it is in
    place before any call is made."""
    import litellm

    hook = _hook_class()
    if not any(isinstance(callback, hook) for callback in litellm.callbacks):
        litellm.callbacks.append(hook())
