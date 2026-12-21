"""Cloud Functions — the two studio lookups the Cloud Function step needs.

- `GET /api/functions/list` fills the step's function picker: the functions a
  connection can see, from the provider registered under `provider`. The
  function dropdown cannot be a declarative `load_options` spec — that is an
  HTTP operation, and Lambda needs SigV4 over an assumed role — so it is a
  first-party lookup, which is what `load_options_method` exists for.
  Lambda's control plane allows 15 requests a second *per account*, shared by
  every API, so a page is cached for 60 s.
- `GET /api/credentials/{id}/aws-setup?purpose=` is what an AWS role
  connection's setup screen shows: the connection's External ID, the principal
  the role must trust, and either a one-click CloudFormation link or the
  template and a CLI command. `purpose` (`functions`, `bedrock` or `both`)
  picks the role's name and its template, which holds that purpose's
  permissions only.
  `GET /api/functions/aws/setup` is the same thing for `purpose=functions`,
  kept for the Cloud Functions screen.

Both decrypt a stored credential to act in the customer's cloud, so both are
`editor` routes. Neither ever returns a secret.
"""

import time
from collections.abc import Mapping
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_plugin_sdk import (
    AwsCredentials,
    FunctionRef,
    IdentityUnavailable,
    SafeHttpClient,
)
from tamtree_plugin_sdk.functions import FunctionError
from tamtree_plugin_sdk.http_client import check_egress_host

from tamtree_server.auth.session import require_workspace
from tamtree_server.credentials.api import _provider
from tamtree_server.credentials.setup_aws import AwsPurpose, aws_role_setup, role_template
from tamtree_server.platform.bounded_cache import BoundedTTLCache
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import ApiError, DepsDep

__all__ = ["aws_setup_router", "functions_router"]

functions_router = APIRouter(prefix="/api/functions", dependencies=[Depends(require_workspace)])
# Setup belongs to the connection, not to Cloud Functions, so it lives under
# the credential's URL — on its own router because `credentials_api` cannot
# import this module (this module imports it).
aws_setup_router = APIRouter(prefix="/api/credentials", dependencies=[Depends(require_workspace)])
WorkspaceDep = Annotated[WorkspaceContext, Depends(require_workspace)]

_LIST_TTL_S = 60.0
_list_cache: BoundedTTLCache[tuple[str, ...], "FunctionOptions"] = BoundedTTLCache(256)


class FunctionOption(BaseModel):
    value: str
    label: str
    description: str = ""


class FunctionOptions(BaseModel):
    options: list[FunctionOption]
    next_cursor: str | None = None
    # A picker that cannot list must still leave the free-text field usable, so
    # a refusal is a sentence here rather than a 4xx/5xx.
    error: str | None = None


class DescribeIn(BaseModel):
    credential_id: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    function: str = ""
    region: str | None = None


class FunctionDescriptionOut(BaseModel):
    """The function's own answer to `describe`. Like `FunctionOptions`, a
    function that can't answer is a sentence in `error`, not a 4xx: the panel
    says it and the hand-typed shapes stay as they are."""

    input_schema: dict[str, Any] | None = None
    output_schema: dict[str, Any] | None = None
    error: str | None = None


class AwsSetup(BaseModel):
    external_id: str
    principal_arn: str | None
    template_url: str | None
    quick_create_url: str | None
    template_body: str
    cli_command: str


class _ServerConnection:
    """`FunctionConnection` for a studio lookup: the stored credential, an
    egress-checked client, and the same AWS identity the node uses."""

    def __init__(
        self, *, workspace_id: str, credential_id: str, credential_type: str, fields: dict[str, str]
    ) -> None:
        self.workspace_id = workspace_id
        self.connection_id = credential_id
        self.credential_type = credential_type
        self._fields = fields
        self._block_private = Settings().egress_block_private_effective()
        self._http: SafeHttpClient | None = None

    @property
    def fields(self) -> Mapping[str, str]:
        return self._fields

    def http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = SafeHttpClient(block_private=self._block_private)
        return self._http  # type: ignore[return-value]

    async def validate_egress(self, host: str, port: int = 443) -> None:
        await check_egress_host(host, port, block_private=self._block_private)

    async def identity_token(self, audience: str) -> str:
        raise IdentityUnavailable("keyless identity is not available yet")

    async def aws_credentials(self, region: str) -> AwsCredentials:
        from tamtree_nodes.functions.aws_identity import aws_credentials_for

        return await aws_credentials_for(
            self.credential_type, self._fields, region=region, session_name="tamtree-studio"
        )

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()


async def _credential(
    deps: DepsDep, workspace_id: str, credential_id: str
) -> tuple[str, dict[str, str]]:
    async with _tx(deps, workspace_id) as conn:
        row = (
            await conn.execute(
                text("SELECT type FROM credentials WHERE id = :id AND workspace_id = :ws"),
                {"id": credential_id, "ws": workspace_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"credential {credential_id} not found")
    try:
        data = await _provider(deps).get(workspace_id, credential_id)
    except KeyError as error:
        raise ApiError(404, "not_found", str(error)) from error
    return str(row.type), data


@functions_router.get("/list")
async def list_functions(
    ctx: WorkspaceDep,
    deps: DepsDep,
    credential_id: Annotated[str, Query(min_length=1)],
    provider: Annotated[str, Query(min_length=1)],
    region: str | None = None,
    cursor: str | None = None,
) -> FunctionOptions:
    implementation = deps.registry.function_providers().get(provider)
    if implementation is None:
        raise ApiError(422, "validation_error", f"no function provider named {provider!r}")
    key = (ctx.workspace_id, credential_id, provider, region or "", cursor or "")
    now = time.monotonic()
    cached = _list_cache.get(key)
    if cached is not None and cached[0] > now:
        return cached[1]
    credential_type, fields = await _credential(deps, ctx.workspace_id, credential_id)
    if credential_type not in implementation.credential_types:
        raise ApiError(
            422,
            "validation_error",
            f"a {credential_type} connection cannot be used with {provider}",
        )
    conn = _ServerConnection(
        workspace_id=ctx.workspace_id,
        credential_id=credential_id,
        credential_type=credential_type,
        fields=fields,
    )
    try:
        page = await implementation.list_functions(conn, region=region, cursor=cursor)
        result = FunctionOptions(
            options=[
                FunctionOption(
                    value=summary.ref.name,
                    label=summary.label,
                    description=_describe(summary.runtime, summary.timeout_s, summary.description),
                )
                for summary in page.functions
            ],
            next_cursor=page.next_cursor,
        )
    except (FunctionError, IdentityUnavailable) as error:
        # Not cached: the fix is usually in the customer's account, and the
        # next attempt should see it.
        return FunctionOptions(options=[], error=str(error))
    finally:
        await conn.aclose()
    _list_cache[key] = (now + _LIST_TTL_S, result)
    return result


@functions_router.post("/describe")
async def describe_function(
    ctx: WorkspaceDep, deps: DepsDep, body: DescribeIn
) -> FunctionDescriptionOut:
    """Ask a Cloud Function step's function what it takes and returns.
    The editor calls this on *Ask the function* and when the step is run from
    the editor, never on save. Not cached: each call is a person asking now."""
    from tamtree_nodes.cloud_function import describe_function as ask

    implementation = deps.registry.function_providers().get(body.provider)
    if implementation is None:
        raise ApiError(422, "validation_error", f"no function provider named {body.provider!r}")
    credential_type, fields = await _credential(deps, ctx.workspace_id, body.credential_id)
    if credential_type not in implementation.credential_types:
        raise ApiError(
            422,
            "validation_error",
            f"a {credential_type} connection cannot be used with {body.provider}",
        )
    conn = _ServerConnection(
        workspace_id=ctx.workspace_id,
        credential_id=body.credential_id,
        credential_type=credential_type,
        fields=fields,
    )
    ref = FunctionRef(name=body.function.strip(), region=(body.region or "").strip() or None)
    try:
        answer = await ask(implementation, conn, ref)
    except (FunctionError, IdentityUnavailable) as error:
        return FunctionDescriptionOut(error=str(error))
    finally:
        await conn.aclose()
    return FunctionDescriptionOut(
        input_schema=answer.input_schema, output_schema=answer.output_schema
    )


@aws_setup_router.get("/{credential_id}/aws-setup")
async def credential_aws_setup(
    ctx: WorkspaceDep,
    deps: DepsDep,
    credential_id: str,
    purpose: Annotated[AwsPurpose, Query()],
) -> AwsSetup:
    return await _aws_setup(deps, ctx.workspace_id, credential_id, purpose)


@functions_router.get("/aws/setup")
async def aws_setup(
    ctx: WorkspaceDep,
    deps: DepsDep,
    credential_id: Annotated[str, Query(min_length=1)],
) -> AwsSetup:
    return await _aws_setup(deps, ctx.workspace_id, credential_id, "functions")


async def _aws_setup(
    deps: DepsDep, workspace_id: str, credential_id: str, purpose: AwsPurpose
) -> AwsSetup:
    credential_type, fields = await _credential(deps, workspace_id, credential_id)
    if credential_type != "aws_role":
        raise ApiError(422, "validation_error", "setup applies to AWS role connections")
    setup = await aws_role_setup(dict(fields), purpose)
    return AwsSetup(
        external_id=setup.external_id,
        principal_arn=setup.principal_arn,
        template_url=setup.template_url,
        quick_create_url=setup.quick_create_url,
        template_body=role_template(purpose),
        cli_command=setup.cli_command,
    )


def _describe(runtime: str | None, timeout_s: int | None, description: str) -> str:
    parts: list[Any] = [part for part in (runtime, description) if part]
    if timeout_s:
        parts.append(f"runs up to {timeout_s} s")
    return " · ".join(str(part) for part in parts)
