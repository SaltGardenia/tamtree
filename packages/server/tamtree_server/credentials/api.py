"""Credentials surface: `/api/credentials` — write-only secret
storage, redacted listing, credential-type registry, and test-connection.

Secrets never appear in list/get responses, run data, or logs. Pattern:
`models_api.py` session auth + envelope crypto.
"""

import secrets
import time
import uuid
from datetime import datetime
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.credential_setup import SetupBlock

from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.oauth import oauth_status
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.credentials.builtin_types import (
    CredentialTypeSpec,
    merged_credential_types,
    oauth_type_spec,
)
from tamtree_server.credentials.envelope import EnvelopeEncryptionProvider, test_connection
from tamtree_server.credentials.setup import (
    HostSetupContext,
    invalid_choice,
    needs_fields,
    public_fields,
    render_step,
    setup_pending,
)
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

__all__ = ["credentials_router"]

credentials_router = APIRouter(prefix="/api/credentials", dependencies=[Depends(require_workspace)])


def _check_uuid(value: str, what: str) -> None:
    try:
        uuid.UUID(value)
    except ValueError as error:
        raise ApiError(422, "validation_error", f"invalid {what}") from error


def _crypto(deps: V1Deps) -> EnvelopeCrypto:
    if deps.crypto is None:
        raise ApiError(500, "internal", "credential crypto is unavailable")
    return deps.crypto


def _provider(deps: V1Deps) -> EnvelopeEncryptionProvider:
    providers = deps.registry.credential_providers()
    provider = providers.get("envelope")
    if provider is None or not isinstance(provider, EnvelopeEncryptionProvider):
        raise ApiError(500, "internal", "envelope credential provider is unavailable")
    return provider


class CredentialCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    type: str = Field(min_length=1, max_length=100)
    data: dict[str, str] = Field(default_factory=dict)


class CredentialUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    data: dict[str, str] | None = None  # absent = keep; empty dict = invalid


class CredentialDataPatch(BaseModel):
    """Fields to merge into the stored data — a setup step saves only its own."""

    data: dict[str, str] = Field(min_length=1)


class StoredField(BaseModel):
    """What the edit page may show of one stored field. `preview` is the value
    for a plain field, `••••` plus the last four characters for a `masked`
    one, and absent for a `secret` one — whose value never leaves the server."""

    name: str
    stored: bool
    preview: str | None = None


_MASK = "••••••••"


def _preview(field: Any, value: str) -> str | None:
    if not value:
        return None
    if field.secret:
        return None
    if field.masked:
        return _MASK + value[-4:] if len(value) > 8 else _MASK
    return value


class CredentialOut(BaseModel):
    id: str
    name: str
    type: str
    #: From the merged spec. The UI keys OAuth affordances — Reconnect,
    #: status, the post-create redirect — on this, never on `type == "oauth2"`,
    #: which silently skips `google_api` and every contributed OAuth type.
    auth_kind: str | None = None
    has_secret: bool
    oauth_status: str | None = None
    #: Credential setup: the first setup step this credential has not done,
    #: or `None` when it is ready. The listing shows "Finish setup" from it.
    setup_pending: str | None = None
    created_at: datetime
    updated_at: datetime


class CredentialPage(BaseModel):
    items: list[CredentialOut]


class CredentialTypePage(BaseModel):
    items: list[CredentialTypeSpec]


class TestConnectionResult(BaseModel):
    ok: bool
    message: str
    latency_ms: int


_CREDENTIAL_SELECT = (
    "SELECT id, name, type, created_at, updated_at, length(data_enc) > 0 AS has_secret,"
    " oauth_state"
    " FROM credentials"
)


async def _oauth_status_for_row(
    provider: EnvelopeEncryptionProvider,
    workspace_id: str,
    row: Any,
    registry: PluginRegistry | None = None,
    data: dict[str, str] | None = None,
) -> str | None:
    spec = oauth_type_spec(str(row.type), registry)
    if spec is None:
        return None
    if row.oauth_state:
        return "pending"
    if not row.has_secret:
        return "pending"
    if data is None:
        try:
            data = await provider.get(workspace_id, str(row.id))
        except KeyError:
            return "pending"
    return oauth_status(spec.auth_kind, data)


async def _out(
    provider: EnvelopeEncryptionProvider,
    workspace_id: str,
    row: Any,
    registry: PluginRegistry | None = None,
) -> CredentialOut:
    """`CredentialOut` with its OAuth status and setup state, decrypting the
    stored data at most once — and only for a type that needs to look."""
    spec = merged_credential_types(registry).get(str(row.type))
    data: dict[str, str] | None = None
    if spec is not None and row.has_secret and (spec.auth_kind == "oauth2" or needs_fields(spec)):
        try:
            data = await provider.get(workspace_id, str(row.id))
        except KeyError:
            data = None
    status = await _oauth_status_for_row(provider, workspace_id, row, registry, data)
    out = _credential_out(row, oauth_status_value=status, registry=registry)
    if spec is not None:
        out.setup_pending = setup_pending(spec, data, status)
    return out


def _credential_out(
    row: Any,
    *,
    oauth_status_value: str | None = None,
    registry: PluginRegistry | None = None,
) -> CredentialOut:
    # `auth_kind` rides along so the UI never has to infer OAuth-ness from the
    # type name — the table, Reconnect and the param picker all have the row.
    spec = merged_credential_types(registry).get(str(row.type))
    return CredentialOut(
        id=str(row.id),
        name=row.name,
        type=row.type,
        auth_kind=spec.auth_kind if spec else None,
        has_secret=bool(row.has_secret),
        oauth_status=oauth_status_value,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _validate_payload(
    deps: V1Deps, type_: str, data: dict[str, str], *, creating: bool = False
) -> None:
    """Validate against the *merged* vocabulary, not just the built-ins.

    Reading `CREDENTIAL_TYPES` directly here would make a contributed type
    listable but unusable — visible in the picker and rejected on save.

    On create only the fields of the type's `create` steps are required: a field
    a later setup step collects (an AWS role's ARN) cannot exist yet, and its
    absence is what `setup_pending` reports rather than a reason to refuse.
    """
    spec = merged_credential_types(deps.registry).get(type_)
    if spec is None:
        raise ApiError(422, "validation_error", f"unknown credential type {type_!r}")
    skip = {"access_token", "refresh_token", "expires_at"} if spec.auth_kind == "oauth2" else set()
    if creating:
        asked = {
            name
            for step in spec.effective_setup()
            if step.stage == "create"
            for name in step.fields
        }
        skip |= {field.name for field in spec.fields if field.name not in asked}
    for field in spec.fields:
        if field.name in skip:
            continue
        if field.required and not str(data.get(field.name, "")).strip():
            raise ApiError(422, "validation_error", f"credential field {field.name!r} is required")
    if reason := invalid_choice(spec, data):
        raise ApiError(422, "validation_error", reason)


def _with_field_defaults(deps: V1Deps, type_: str, data: dict[str, str]) -> dict[str, str]:
    """Fill blank fields from the spec's `default` — create only.

    Runs *before* validation, so a required field the type can answer for itself
    (LinkedIn's fixed authorize/token URLs) no longer has to be retyped exactly
    by every author. An unknown type is left alone for `_validate_payload` to
    reject with the right message.
    """
    spec = merged_credential_types(deps.registry).get(type_)
    if spec is None:
        return data
    filled = dict(data)
    for field in spec.fields:
        if field.default is not None and not str(filled.get(field.name, "")).strip():
            filled[field.name] = field.default
    return filled


def _generated_fields(deps: V1Deps, type_: str) -> list[str]:
    spec = merged_credential_types(deps.registry).get(type_)
    return [field.name for field in spec.fields if field.generated] if spec else []


def _with_generated_fields(deps: V1Deps, type_: str, data: dict[str, str]) -> dict[str, str]:
    """Write every `generated` field — create only, and never from the client.

    A value the client sent is refused rather than overwritten: silently
    replacing it would let a caller believe the id they chose is the one the
    role now trusts. The value is unguessable and prefixed so a customer can
    recognise it in their trust policy.
    """
    filled = dict(data)
    for name in _generated_fields(deps, type_):
        if str(filled.get(name, "")).strip():
            raise ApiError(422, "validation_error", f"credential field {name!r} is set by Tamtree")
        filled[name] = f"tamtree-{secrets.token_hex(16)}"
    return filled


async def _keep_generated_fields(
    deps: V1Deps,
    provider: Any,
    workspace_id: str,
    credential_id: str,
    type_: str,
    data: dict[str, str],
) -> dict[str, str]:
    """An update replaces the whole payload; a `generated` field survives it.
    Omitted, it is carried over; sent unchanged, it is accepted; changed, it is
    refused — the stored value is the one the customer's trust policy names."""
    names = _generated_fields(deps, type_)
    if not names:
        return data
    stored = await provider.get(workspace_id, credential_id)
    kept = dict(data)
    for name in names:
        sent = str(kept.get(name, "")).strip()
        if sent and sent != stored.get(name, ""):
            raise ApiError(422, "validation_error", f"credential field {name!r} is set by Tamtree")
        kept[name] = stored.get(name, "")
    return kept


async def _with_workspace_bot(
    workspace_id: str, type_: str, data: dict[str, str]
) -> dict[str, str]:
    """sheet-records 3b: a `google_workspace_bot` connection's email is the
    workspace's bot, made now if this is the workspace's first. It replaces the
    placeholder `_with_generated_fields` wrote: the address is Google's, so it
    is only known once the bot exists."""
    if type_ != "google_workspace_bot":
        return data
    from tamtree_nodes.google_identity import GoogleIdentityUnavailable, ensure_workspace_bot

    try:
        async with httpx.AsyncClient(timeout=30) as http:
            email = await ensure_workspace_bot(
                http, workspace_id=workspace_id, project=Settings().google_bot_project
            )
    except GoogleIdentityUnavailable as error:
        raise ApiError(422, "validation_error", str(error)) from error
    except httpx.HTTPError as error:
        raise ApiError(502, "upstream_error", "Google could not be reached") from error
    return {**data, "client_email": email}


async def _refuse_own_account_role(type_: str, data: dict[str, str]) -> None:
    """On a hosted install, an `aws_role` connection may not name a role
    in the install's own AWS account. Refused at save as well as at Test and at
    call, so the mistake surfaces where it is made."""
    if type_ != "aws_role" or not data.get("role_arn", "").strip():
        return
    from tamtree_nodes.functions.aws_identity import refuse_own_account
    from tamtree_plugin_sdk import IdentityUnavailable

    try:
        await refuse_own_account(data["role_arn"])
    except IdentityUnavailable as error:
        raise ApiError(422, "validation_error", f"Role ARN: {error}.") from error


async def _fetch(conn: AsyncConnection, workspace_id: str, credential_id: str) -> Any:
    _check_uuid(credential_id, "credential id")
    row = (
        await conn.execute(
            text(f"{_CREDENTIAL_SELECT} WHERE id = :id AND workspace_id = :ws"),
            {"id": credential_id, "ws": workspace_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"credential {credential_id} not found")
    return row


@credentials_router.get("/types")
async def list_credential_types(deps: DepsDep) -> CredentialTypePage:
    """Built-in types plus every contributed one.

    A clash between contributors already refused the boot, so this merge can
    never be where a type is silently shadowed. Each carries its *effective*
    setup — declared or derived — so the UI renders every type's steps one way
    and never infers them."""
    # sheet-records 3b: the Google bot is only offered where the operator set
    # up a project to make bots in; anywhere else creating one is refused.
    offered = {
        name: spec
        for name, spec in merged_credential_types(deps.registry).items()
        if name != "google_workspace_bot" or Settings().google_bot_project
    }
    return CredentialTypePage(
        items=[
            spec.model_copy(update={"setup": spec.effective_setup()}) for spec in offered.values()
        ]
    )


@credentials_router.get("")
async def list_credentials(ctx: WorkspaceDep, deps: DepsDep) -> CredentialPage:
    provider = _provider(deps)
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(f"{_CREDENTIAL_SELECT} WHERE workspace_id = :ws ORDER BY name"),
                {"ws": ctx.workspace_id},
            )
        ).all()
    items: list[CredentialOut] = []
    for row in rows:
        items.append(await _out(provider, ctx.workspace_id, row, deps.registry))
    return CredentialPage(items=items)


@credentials_router.post("", status_code=201)
async def create_credential(
    body: CredentialCreate, ctx: WorkspaceDep, deps: DepsDep
) -> CredentialOut:
    data = _with_generated_fields(deps, body.type, _with_field_defaults(deps, body.type, body.data))
    _validate_payload(deps, body.type, data, creating=True)
    await _refuse_own_account_role(body.type, data)
    data = await _with_workspace_bot(ctx.workspace_id, body.type, data)
    provider = _provider(deps)
    async with _tx(deps, ctx.workspace_id) as conn:
        existing = (
            await conn.execute(
                text("SELECT id FROM credentials WHERE workspace_id = :ws AND name = :name"),
                {"ws": ctx.workspace_id, "name": body.name},
            )
        ).first()
        if existing is not None:
            raise ApiError(409, "conflict", f"a credential named {body.name!r} already exists")
        credential_id = await provider.create(
            conn, ctx.workspace_id, name=body.name, type_=body.type, data=data
        )
        row = await _fetch(conn, ctx.workspace_id, credential_id)
    return await _out(provider, ctx.workspace_id, row, deps.registry)


@credentials_router.put("/{credential_id}")
async def update_credential(
    credential_id: str, body: CredentialUpdate, ctx: WorkspaceDep, deps: DepsDep
) -> CredentialOut:
    provider = _provider(deps)
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch(conn, ctx.workspace_id, credential_id)
        if body.name is not None and body.name != row.name:
            clash = (
                await conn.execute(
                    text(
                        "SELECT id FROM credentials WHERE workspace_id = :ws AND name = :name"
                        " AND id != :id"
                    ),
                    {"ws": ctx.workspace_id, "name": body.name, "id": credential_id},
                )
            ).first()
            if clash is not None:
                raise ApiError(409, "conflict", f"a credential named {body.name!r} already exists")
            await conn.execute(
                text(
                    "UPDATE credentials SET name = :name, updated_at = now()"
                    " WHERE id = :id AND workspace_id = :ws"
                ),
                {"name": body.name, "id": credential_id, "ws": ctx.workspace_id},
            )
        if body.data is not None:
            data = await _keep_generated_fields(
                deps, provider, ctx.workspace_id, credential_id, row.type, body.data
            )
            _validate_payload(deps, row.type, data)
            await _refuse_own_account_role(row.type, data)
            await provider.put(ctx.workspace_id, credential_id, data)
        row = await _fetch(conn, ctx.workspace_id, credential_id)
    return await _out(provider, ctx.workspace_id, row, deps.registry)


@credentials_router.patch("/{credential_id}/data")
async def patch_credential_data(
    credential_id: str, body: CredentialDataPatch, ctx: WorkspaceDep, deps: DepsDep
) -> CredentialOut:
    """Merge fields into the stored data (credential setup).

    A setup step saves only the fields it collects. `PUT` replaces the whole
    blob — right for rotating a secret, wrong here, where it would wipe what an
    earlier step stored. A generated field is refused, as on every write, and a
    required field may not be blanked.
    """
    provider = _provider(deps)
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch(conn, ctx.workspace_id, credential_id)
        spec = merged_credential_types(deps.registry).get(str(row.type))
        if spec is None:
            raise ApiError(422, "validation_error", f"unknown credential type {row.type!r}")
        known = {field.name: field for field in spec.fields}
        for name, value in body.data.items():
            field = known.get(name)
            if field is None:
                raise ApiError(422, "validation_error", f"unknown credential field {name!r}")
            if field.generated:
                raise ApiError(
                    422, "validation_error", f"credential field {name!r} is set by Tamtree"
                )
            if field.required and not value.strip():
                raise ApiError(422, "validation_error", f"credential field {name!r} is required")
        if reason := invalid_choice(spec, body.data):
            raise ApiError(422, "validation_error", reason)
        try:
            stored = await provider.get(ctx.workspace_id, credential_id)
        except KeyError:
            stored = {}
        merged = {**stored, **body.data}
        await _refuse_own_account_role(str(row.type), merged)
        await provider.put(ctx.workspace_id, credential_id, merged)
        row = await _fetch(conn, ctx.workspace_id, credential_id)
    return await _out(provider, ctx.workspace_id, row, deps.registry)


@credentials_router.get("/{credential_id}/fields")
async def credential_stored_fields(
    credential_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> list[StoredField]:
    """Which of the type's fields are stored, and what of each may be shown.

    The edit page fills a plain field with its value and shows a saved
    secret or masked one as dots, so nobody has to wonder whether the ARN
    they pasted last week is still there — without a secret ever leaving.
    """
    provider = _provider(deps)
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch(conn, ctx.workspace_id, credential_id)
    spec = merged_credential_types(deps.registry).get(str(row.type))
    if spec is None:
        return []
    try:
        data = await provider.get(ctx.workspace_id, credential_id)
    except KeyError:
        data = {}
    out: list[StoredField] = []
    for field in spec.fields:
        if field.generated:
            continue
        value = str(data.get(field.name, "")).strip()
        out.append(StoredField(name=field.name, stored=bool(value), preview=_preview(field, value)))
    return out


@credentials_router.get("/{credential_id}/setup/{step_id}")
async def credential_setup_step(
    credential_id: str,
    step_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    choice: str | None = Query(default=None, max_length=100),
) -> list[SetupBlock]:
    """What one setup step shows for this credential: its static guidance with
    the credential's non-secret fields filled in, then its provider's.
    An unknown `choice` falls back to the one the step stored, then to the
    step's default."""
    provider = _provider(deps)
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch(conn, ctx.workspace_id, credential_id)
    spec = merged_credential_types(deps.registry).get(str(row.type))
    step = next((s for s in spec.effective_setup() if s.id == step_id), None) if spec else None
    if spec is None or step is None:
        raise ApiError(404, "not_found", f"credential setup step {step_id!r} not found")
    try:
        data = await provider.get(ctx.workspace_id, credential_id)
    except KeyError:
        data = {}
    setup_ctx = HostSetupContext(
        credential_id=credential_id,
        workspace_id=ctx.workspace_id,
        credential_type=spec.type,
        public_url=Settings().public_url,
        public_fields=public_fields(spec, data),
    )
    return await render_step(step, setup_ctx, choice, deps.registry)


#: How many dependent names a 409 spells out before it summarizes. One skills
#: import binds the same credential to every skill it found, so a repo
#: with thirty SKILL.md files would otherwise answer with a wall of names — and
#: the message exists to make the user reconsider, which a wall does not.
_MAX_NAMED_DEPENDENTS = 8


def _dependents_phrase(noun: str, names: list[str]) -> str:
    """`3 skills (a, b, c)` — the listed half of a delete refusal."""
    plural = "" if len(names) == 1 else "s"
    shown = names[:_MAX_NAMED_DEPENDENTS]
    listed = ", ".join(shown)
    if len(names) > len(shown):
        listed += f", and {len(names) - len(shown)} more"
    return f"{len(names)} {noun}{plural} ({listed})"


@credentials_router.delete("/{credential_id}", status_code=204)
async def delete_credential(
    credential_id: str, ctx: WorkspaceDep, deps: DepsDep, force: bool = False
) -> None:
    """Refuses by default when MCP servers or skills depend on this credential.

    `0016_mcp_server_credential` links servers with `ON DELETE SET NULL`, so a
    delete here does not fail -- it silently unlinks every server using this
    credential and degrades each to unauthenticated. That is the right
    *database* behaviour (better than cascading a server away) and a bad thing
    to do without telling anyone: it is exactly how a working Fal.AI server
    ended up making unauthenticated calls while still reporting healthy.

    Skills bound to a private repository (migration 0088) are counted the same
    way, and lose access more sharply: `skill_source_refs.credential_id` has no
    FK, so a forced delete leaves the id dangling and the next update check
    answers 422 about a credential that no longer exists. There is no endpoint
    to re-attach one -- the documented fix is to re-import the skill -- which is
    the other reason to make the user look at the list first.

    So the caller is shown what depends on it and must opt in with `force`.
    Rotating a key needs no delete at all -- `PUT /credentials/{id}` replaces
    the secret in place, every server keeps its link, and every skill picks the
    new secret up on its next fetch.
    """
    provider = _provider(deps)
    if not force:
        async with _tx(deps, ctx.workspace_id) as conn:
            servers = [
                str(row.name)
                for row in (
                    await conn.execute(
                        text(
                            "SELECT name FROM mcp_servers WHERE credential_id = :id"
                            " AND workspace_id = :ws ORDER BY name"
                        ),
                        {"id": credential_id, "ws": ctx.workspace_id},
                    )
                ).all()
            ]
            skills = [
                str(row.name)
                for row in (
                    await conn.execute(
                        text(
                            "SELECT s.name FROM skill_source_refs r"
                            " JOIN skills s ON s.id = r.skill_id"
                            " WHERE r.credential_id = CAST(:id AS uuid)"
                            " AND r.workspace_id = :ws ORDER BY s.name"
                        ),
                        {"id": credential_id, "ws": ctx.workspace_id},
                    )
                ).all()
            ]
        phrases = [
            _dependents_phrase(noun, names)
            for noun, names in (("MCP server", servers), ("skill", skills))
            if names
        ]
        if phrases:
            raise ApiError(
                409,
                "conflict",
                f"{' and '.join(phrases)} would lose access to this credential. "
                "Rotate the key instead, or delete with force=true.",
            )
    try:
        await provider.delete(ctx.workspace_id, credential_id)
    except KeyError as error:
        raise ApiError(404, "not_found", str(error)) from error


@credentials_router.post("/{credential_id}/test")
async def test_credential(
    credential_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> TestConnectionResult:
    provider = _provider(deps)
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch(conn, ctx.workspace_id, credential_id)
    try:
        data = await provider.get(ctx.workspace_id, credential_id)
    except KeyError as error:
        raise ApiError(404, "not_found", str(error)) from error
    if row.type == "google_workspace_bot":
        ok, message, latency_ms = await _probe_workspace_bot(ctx.workspace_id, data)
        return TestConnectionResult(ok=ok, message=message, latency_ms=latency_ms)
    settings = Settings()
    ok, message, latency_ms = await test_connection(
        type_=row.type,
        data=data,
        block_private=settings.egress_block_private_effective(),
        types=merged_credential_types(deps.registry),
    )
    return TestConnectionResult(ok=ok, message=message, latency_ms=latency_ms)


async def _probe_workspace_bot(workspace_id: str, data: dict[str, str]) -> tuple[bool, str, int]:
    """sheet-records 3b: the bot works when Google hands Tamtree a token as it.
    Which sheets it can open is up to whoever shares them, so that is not
    tested here; a step that cannot open one says whom to share it with."""
    from tamtree_nodes.google_identity import GoogleIdentityUnavailable, bot_token

    started = time.monotonic()
    email = data.get("client_email", "")
    try:
        async with httpx.AsyncClient(timeout=30) as http:
            await bot_token(
                http,
                email=email,
                workspace_id=workspace_id,
                scopes=["https://www.googleapis.com/auth/spreadsheets"],
            )
    except GoogleIdentityUnavailable as error:
        return False, str(error), int((time.monotonic() - started) * 1000)
    except httpx.HTTPError:
        return False, "Google could not be reached", int((time.monotonic() - started) * 1000)
    return True, f"connected as {email}", int((time.monotonic() - started) * 1000)


def assert_response_has_no_secrets(payload: str) -> None:
    """Test helper: fail if a serialized response smells like a stored secret."""
    lowered = payload.lower()
    for needle in ("sk-live", "api_key", "password", "token"):
        if needle in lowered and f'"{needle}":' in lowered:
            raise AssertionError(f"response leaked secret field {needle!r}")
