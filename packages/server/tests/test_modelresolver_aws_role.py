"""The server's key source for role-backed Bedrock models (`bedrock_role_keys`):
what it asks `aws_identity` for, and how it classifies what goes wrong.

A role Tamtree cannot assume is the author's to fix, so it is a
`NodeConfigurationError` (never retried); STS throttling or an unreachable
endpoint is a `StepExecutionError` (the step's retry setting decides). Both
reach the step unwrapped, as the cascade's last error."""

from typing import Any, cast

import pytest
from botocore.exceptions import (  # type: ignore[import-untyped]
    ClientError,
    EndpointConnectionError,
    NoCredentialsError,
)
from tamtree_ai.providers import aws_role_credentials
from tamtree_ai.providers.aws_role_credentials import AwsRoleReference
from tamtree_plugin_sdk import (
    AwsCredentials,
    FunctionTrustError,
    IdentityUnavailable,
    NodeConfigurationError,
    StepExecutionError,
)
from tamtree_server.models import resolver as modelresolver
from tamtree_server.models.resolver import (
    MODELS_SESSION_NAME,
    PostgresModelResolver,
    bedrock_role_keys,
)

_REFERENCE = AwsRoleReference(
    connection_id="22222222-2222-2222-2222-222222222222",
    role_arn="arn:aws:iam::123456789012:role/tamtree-bedrock",
    external_id="tamtree-ext-1",
)
_KEYS = AwsCredentials(access_key_id="ASIA", secret_access_key="s", session_token="t")


def _failing_with(error: BaseException) -> Any:
    async def aws_credentials_for(*args: Any, **kwargs: Any) -> AwsCredentials:
        raise error

    return aws_credentials_for


def _wrapped(cause: BaseException) -> IdentityUnavailable:
    """What `aws_identity` raises for an STS failure: the cause underneath."""
    error = IdentityUnavailable("AssumeRole failed")
    error.__cause__ = cause
    return error


async def test_a_model_session_is_named_for_models(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: dict[str, Any] = {}

    async def aws_credentials_for(
        credential_type: str, fields: dict[str, str], **kwargs: Any
    ) -> AwsCredentials:
        asked.update(credential_type=credential_type, fields=fields, **kwargs)
        return _KEYS

    monkeypatch.setattr(
        "tamtree_nodes.functions.aws_identity.aws_credentials_for", aws_credentials_for
    )
    assert await bedrock_role_keys(_REFERENCE, "eu-central-1") == _KEYS
    assert asked == {
        "credential_type": "aws_role",
        "fields": {"role_arn": _REFERENCE.role_arn, "external_id": _REFERENCE.external_id},
        "region": "eu-central-1",
        "session_name": MODELS_SESSION_NAME,
        "purpose": "models",
    }
    assert MODELS_SESSION_NAME == "tamtree-models"


@pytest.mark.parametrize(
    "error",
    [
        FunctionTrustError("Tamtree could not assume the role.", missing="a trust policy"),
        IdentityUnavailable("this AWS role connection has no role ARN yet"),
        _wrapped(ClientError({"Error": {"Code": "ValidationError"}}, "AssumeRole")),
        _wrapped(NoCredentialsError()),  # a self-host with no AWS identity of its own
    ],
)
async def test_a_role_tamtree_cannot_assume_is_never_retried(
    monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    monkeypatch.setattr(
        "tamtree_nodes.functions.aws_identity.aws_credentials_for", _failing_with(error)
    )
    with pytest.raises(NodeConfigurationError, match=r"^Bedrock: ") as raised:
        await bedrock_role_keys(_REFERENCE, "us-east-1")
    if isinstance(error, FunctionTrustError):
        assert "a trust policy" in str(raised.value)  # names what to add


@pytest.mark.parametrize(
    "cause",
    [
        ClientError({"Error": {"Code": "Throttling"}}, "AssumeRole"),
        ClientError({"Error": {"Code": "ServiceUnavailable"}}, "AssumeRole"),
        EndpointConnectionError(endpoint_url="https://sts.us-east-1.amazonaws.com"),
    ],
)
async def test_a_passing_sts_failure_is_retryable(
    monkeypatch: pytest.MonkeyPatch, cause: BaseException
) -> None:
    monkeypatch.setattr(
        "tamtree_nodes.functions.aws_identity.aws_credentials_for",
        _failing_with(_wrapped(cause)),
    )
    with pytest.raises(StepExecutionError, match="could not issue keys just now"):
        await bedrock_role_keys(_REFERENCE, "us-east-1")


def test_building_a_resolver_registers_the_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """The resolver is what puts a role reference on a profile, so any process
    that builds one can also turn that reference into keys."""
    monkeypatch.setattr(aws_role_credentials, "_source", None)
    PostgresModelResolver(cast(Any, None), cast(Any, None))
    assert aws_role_credentials._source is modelresolver.bedrock_role_keys
