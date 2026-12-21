"""Models surface: `/api/models` — model-profile CRUD, the
test-connection probe, and the global `model_pricing` price book, all behind
session auth (pattern: `studio.py`).

Layering (rule 3): this module imports **only** `tamtree_ai.providers.models`
(the litellm-only Router layer) — never `tamtree_ai.providers.chat_model`, whose
langchain adapter must stay inside `packages/ai`.

API keys never come back out: a profile's key is written to a `credentials`
row via the envelope crypto (`crypto.py`) and surfaces only as the
`has_credential` bool. The pricing routes are declared before the
`/{profile_id}` routes so "pricing" never parses as a profile id.
"""

import json
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_ai.providers.models import FAKE_PROVIDER, TestConnectionResult
from tamtree_kernel.ids import uuid7

from tamtree_server.auth.crypto import EnvelopeCrypto, credential_aad
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.models.cost_bands import UNPRICED_PREDICATE
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

__all__ = ["models_router"]

models_router = APIRouter(prefix="/api/models", dependencies=[Depends(require_workspace)])

#: What a profile is for (migration 0076's CHECK). Not a provider list and
#: not a capability claim — LiteLLM decides what a model can actually do at call
#: time; this is what the *pickers* filter on and what shape the probe uses.
MODALITIES = ("chat", "embedding", "rerank")
_MODALITY_PATTERN = f"^({'|'.join(MODALITIES)})$"

#: The two `params` keys `_litellm_params` reads as the endpoint.
_BASE_URL_PARAMS = ("base_url", "api_base")


def _check_uuid(value: str, what: str) -> None:
    try:
        uuid.UUID(value)
    except ValueError as error:
        raise ApiError(422, "validation_error", f"invalid {what}") from error


def _crypto(deps: V1Deps) -> EnvelopeCrypto:
    if deps.crypto is None:
        raise ApiError(500, "internal", "credential crypto is unavailable")
    return deps.crypto


# -- schemas ----------------------------------------------------------------


class ModelProfileCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    provider: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=200)
    params: dict[str, Any] = Field(default_factory=dict)
    api_key: str | None = None
    aws_credential: dict[str, str] | None = None
    #: A Bedrock model's shared `aws_role` connection (Credentials page), used
    #: in place of keys. The model points at it; it never owns it.
    connection_id: str | None = None
    is_default: bool = False
    modality: str = Field(default="chat", pattern=_MODALITY_PATTERN)
    #: Collections to join, appended to each one's tail. A new profile is never
    #: made a collection's default by joining it — position 0 is a deliberate
    #: choice made on the collection's own page, not a side effect of the order
    #: profiles happened to be created in.
    collection_ids: list[str] = Field(default_factory=list)


class ModelProfileUpdate(BaseModel):
    """Partial update. Each credential field is tri-state: absent/None = keep
    the stored credential, an empty value (``""`` for `api_key` and
    `connection_id`, ``{}`` for `aws_credential`) = remove it, anything else =
    replace it. A request may carry at most one of `api_key` /
    `aws_credential` / `connection_id` (a profile holds one credential row).
    Removing or replacing a connection only unpoints the model: the connection
    is shared and stays."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    provider: str | None = Field(default=None, min_length=1, max_length=100)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    params: dict[str, Any] | None = None
    api_key: str | None = None
    aws_credential: dict[str, str] | None = None
    connection_id: str | None = None
    is_default: bool | None = None
    modality: str | None = Field(default=None, pattern=_MODALITY_PATTERN)
    #: Absent = leave membership alone. Present = the complete set: collections
    #: not listed are left, listed ones joined at the tail. Position within a
    #: collection the profile already belongs to is never disturbed — a save on
    #: this form must not silently re-point a collection's default.
    collection_ids: list[str] | None = None


class ModelCredentialRef(BaseModel):
    """Which credential row a profile points at — never what is in it. For an
    `aws_role` connection this is the shared connection the model page links
    to; for `api_key` / `aws_sigv4` it is the model's own key row."""

    id: str
    name: str
    type: str


class ModelProfileOut(BaseModel):
    """A profile as the models page sees it: the key is redacted to a bool."""

    id: str
    name: str
    provider: str
    model: str
    params: dict[str, Any]
    is_default: bool
    has_credential: bool
    credential: ModelCredentialRef | None = None
    #: What the profile is for — `chat` | `embedding` | `rerank`.
    modality: str
    #: The model collections this profile belongs to. A flat set: which
    #: collections, not where in them. Order — and therefore which model a
    #: collection tries first — is writable only through
    #: `PUT /api/model-collections/{id}/members`.
    collection_ids: list[str]
    created_at: datetime
    updated_at: datetime


class ModelProfilePage(BaseModel):
    items: list[ModelProfileOut]


class ModelPricingOut(BaseModel):
    id: str
    provider: str
    model: str
    input_per_1k: Decimal
    output_per_1k: Decimal

    #: `operator` (a rate somebody typed or negotiated) or `catalog` (a
    #: public rate written by `tamtree pricing refresh`, which will overwrite
    #: it again next time and which prices at the estimated rung, not the exact
    #: one). The scheduled refresh never touches an `operator` row.
    source: str
    updated_at: datetime


class ModelPricingPage(BaseModel):
    items: list[ModelPricingOut]


class ModelPricingUpdate(BaseModel):
    input_per_1k: Decimal = Field(ge=0, le=Decimal("999999.999999"))
    output_per_1k: Decimal = Field(ge=0, le=Decimal("999999.999999"))


class ModelPricingCreate(ModelPricingUpdate):
    """`(provider, model)` is the book's key and cannot be edited after the
    fact — a row that names the wrong model is deleted and re-added, because
    renaming one silently re-prices every future call for both names."""

    provider: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=200)


class UnpricedModel(BaseModel):
    """A `(provider, model)` pair that spent tokens nothing could price.

    Not a `model_pricing` row — the opposite, a hole in the book, read back off
    `usage_ledger`. It is what turns "add a price row" from advice into a list.
    """

    provider: str
    model: str
    calls: int
    tokens_in: int
    tokens_out: int
    last_seen_at: datetime


class UnpricedModelPage(BaseModel):
    items: list[UnpricedModel]
    window_days: int


_PROFILE_SELECT = (
    "SELECT p.id, p.name, p.provider, p.model, p.params, p.is_default, p.modality,"
    " p.credential_id IS NOT NULL AS has_credential, p.created_at, p.updated_at,"
    " p.credential_id, c.name AS credential_name, c.type AS credential_type"
    " FROM model_profiles p"
    " LEFT JOIN credentials c ON c.id = p.credential_id"
)


def _profile_out(row: Any, collection_ids: list[str] | None = None) -> ModelProfileOut:
    return ModelProfileOut(
        id=str(row.id),
        name=row.name,
        provider=row.provider,
        model=row.model,
        params=row.params or {},
        is_default=row.is_default,
        has_credential=row.has_credential,
        credential=(
            ModelCredentialRef(
                id=str(row.credential_id), name=row.credential_name, type=row.credential_type
            )
            if row.credential_id is not None and row.credential_type is not None
            else None
        ),
        modality=str(row.modality or "chat"),
        collection_ids=collection_ids or [],
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _memberships(
    conn: AsyncConnection, workspace_id: str, profile_ids: list[str]
) -> dict[str, list[str]]:
    """Which collections each profile belongs to, in one round trip.

    Ordered by collection name so the chips render stably; the *position*
    inside each collection is deliberately not returned, because this API
    cannot set it (see `ModelProfileUpdate.collection_ids`).
    """
    if not profile_ids:
        return {}
    rows = (
        await conn.execute(
            text(
                "SELECT m.profile_id, m.collection_id FROM model_collection_members m"
                " JOIN model_collections c ON c.id = m.collection_id"
                " WHERE m.workspace_id = :ws"
                " AND m.profile_id = ANY(CAST(:ids AS uuid[]))"
                " ORDER BY c.name"
            ),
            {"ws": workspace_id, "ids": profile_ids},
        )
    ).all()
    out: dict[str, list[str]] = {}
    for row in rows:
        out.setdefault(str(row.profile_id), []).append(str(row.collection_id))
    return out


async def _apply_memberships(
    conn: AsyncConnection,
    workspace_id: str,
    profile_id: str,
    modality: str,
    collection_ids: list[str],
) -> None:
    """Make this profile's membership exactly `collection_ids`.

    **Joins append to the tail; leaves renumber what remains.** A join must
    never land at position 0 — that is the collection's default and a
    decision made on the collection's own page, not a side effect of saving a
    model. A leave must never leave a hole, least of all at the head: every
    "the collection's default" lookup keys off position 0, so a gap there is a
    collection that resolves to nothing while still listing members.

    Collections the profile already belongs to are left completely alone,
    position included, so a save on the model form cannot re-point a
    collection's default.
    """
    for collection_id in collection_ids:
        _check_uuid(collection_id, "collection id")
    wanted = list(dict.fromkeys(collection_ids))

    if wanted:
        found = {
            str(row.id): (str(row.modality or "chat"), row.name)
            for row in (
                await conn.execute(
                    text(
                        "SELECT id, modality, name FROM model_collections"
                        " WHERE workspace_id = :ws AND id = ANY(CAST(:ids AS uuid[]))"
                    ),
                    {"ws": workspace_id, "ids": wanted},
                )
            ).all()
        }
        missing = [cid for cid in wanted if cid not in found]
        if missing:
            raise ApiError(404, "not_found", f"no such model collection(s): {', '.join(missing)}")
        # Same rule `model_collections_api.set_members` enforces from the other
        # side: a chat profile in the Embedding collection reproduces the exact
        # bug model collections exist to fix.
        mismatched = [name for cid, (kind, name) in found.items() if kind != modality]
        if mismatched:
            raise ApiError(
                422,
                "modality_mismatch",
                f"this is a {modality} model — {', '.join(sorted(mismatched))}"
                f" hold{'s' if len(mismatched) == 1 else ''} models of another kind.",
            )

    current = {
        str(row.collection_id)
        for row in (
            await conn.execute(
                text(
                    "SELECT collection_id FROM model_collection_members"
                    " WHERE workspace_id = :ws AND profile_id = :pid"
                ),
                {"ws": workspace_id, "pid": profile_id},
            )
        ).all()
    }
    for collection_id in [cid for cid in wanted if cid not in current]:
        await conn.execute(
            text(
                "INSERT INTO model_collection_members"
                " (collection_id, profile_id, workspace_id, position)"
                " SELECT :cid, :pid, :ws,"
                " COALESCE(MAX(position) + 1, 0) FROM model_collection_members"
                " WHERE collection_id = :cid"
            ),
            {"cid": collection_id, "pid": profile_id, "ws": workspace_id},
        )
    for collection_id in sorted(current - set(wanted)):
        await conn.execute(
            text(
                "DELETE FROM model_collection_members"
                " WHERE collection_id = :cid AND profile_id = :pid AND workspace_id = :ws"
            ),
            {"cid": collection_id, "pid": profile_id, "ws": workspace_id},
        )
        # Close the gap the delete left. Dense by construction is what every
        # "position 0 is the default" reader depends on.
        await conn.execute(
            text(
                "UPDATE model_collection_members m SET position = ranked.rn - 1"
                " FROM (SELECT profile_id,"
                " row_number() OVER (ORDER BY position) AS rn"
                " FROM model_collection_members WHERE collection_id = :cid) ranked"
                " WHERE m.collection_id = :cid AND m.profile_id = ranked.profile_id"
                " AND m.position <> ranked.rn - 1"
            ),
            {"cid": collection_id},
        )
    if wanted or current:
        await conn.execute(
            text(
                "UPDATE model_collections SET updated_at = now()"
                " WHERE workspace_id = :ws AND id = ANY(CAST(:ids AS uuid[]))"
            ),
            {"ws": workspace_id, "ids": sorted(set(wanted) | current)},
        )


async def _fetch_profile(conn: AsyncConnection, workspace_id: str, profile_id: str) -> Any:
    _check_uuid(profile_id, "profile id")
    row = (
        await conn.execute(
            text(f"{_PROFILE_SELECT} WHERE p.id = :id AND p.workspace_id = :ws"),
            {"id": profile_id, "ws": workspace_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"model profile {profile_id} not found")
    return row


async def _check_name_free(
    conn: AsyncConnection, workspace_id: str, name: str, *, exclude_id: str | None = None
) -> None:
    """Profiles route by name — duplicates would be ambiguous."""
    row = (
        await conn.execute(
            text(
                "SELECT id FROM model_profiles WHERE workspace_id = :ws AND name = :name"
                " AND (CAST(:exclude AS uuid) IS NULL OR id != CAST(:exclude AS uuid))"
            ),
            {"ws": workspace_id, "name": name, "exclude": exclude_id},
        )
    ).first()
    if row is not None:
        raise ApiError(409, "conflict", f"a model profile named {name!r} already exists")


# -- credential payload validation -------------------------------------------

# The `aws_sigv4` payload: access keys only. The reserved
# `aws_role_arn`/`aws_external_id` are gone — a Bedrock model that assumes
# a role points at an `aws_role` connection instead.
_AWS_SIGV4_REQUIRED = ("aws_access_key_id", "aws_secret_access_key")
_AWS_SIGV4_KEYS = (
    *_AWS_SIGV4_REQUIRED,
    "aws_session_token",
    "aws_region_name",
)


def _validate_aws_credential(cred: dict[str, str]) -> str:
    """Validate an `aws_credential` payload and return the JSON to encrypt.
    Only the schema keys are allowed; the two required keys must be non-empty.
    Empty values are dropped so the stored blob carries only what was set."""
    unknown = sorted(set(cred) - set(_AWS_SIGV4_KEYS))
    if unknown:
        raise ApiError(422, "validation_error", f"unknown AWS credential field(s): {unknown}")
    for key in _AWS_SIGV4_REQUIRED:
        if not cred.get(key):
            raise ApiError(422, "validation_error", f"{key} is required for an AWS credential")
    return json.dumps({key: cred[key] for key in _AWS_SIGV4_KEYS if cred.get(key)})


def _validate_base_url(params: dict[str, Any] | None) -> None:
    """A server address must be an absolute http(s) URL.

    `params` is plaintext JSONB accepted as-is, and the field is
    offered for *every* non-Bedrock provider — so a typo that used to be
    impossible to make now fails at call time with a provider error that names
    the model rather than the address. Checked here, where the message can name
    the field.

    Scheme and host only: no reachability probe, because that is exactly what
    Test connection is for, and a create request that blocks on a network round
    trip is a create request that times out when the address is wrong.
    """
    if not params:
        return
    for key in _BASE_URL_PARAMS:
        value = params.get(key)
        if value is None or value == "":
            continue
        parsed = urlparse(str(value))
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ApiError(
                422,
                "validation_error",
                f"{key} must be a full address starting with http:// or https://",
            )


def _reject_aws_params(params: dict[str, Any] | None) -> None:
    """Close the plaintext-JSONB footgun: AWS secrets must go through the
    encrypted credential, never `model_profiles.params`. Only the non-secret
    `aws_region_name` routing param is allowed there."""
    if not params:
        return
    for key in params:
        if key.startswith("aws_") and key != "aws_region_name":
            raise ApiError(
                422, "validation_error", "AWS secrets belong in the credential, not params"
            )


async def _store_model_credential(
    conn: AsyncConnection,
    crypto: EnvelopeCrypto,
    workspace_id: str,
    profile_name: str,
    plaintext: str,
    cred_type: str,
    existing_credential_id: str | None,
) -> str:
    """Write an opaque credential string into `credentials` under the
    given `type` and return the row id. For `api_key` the plaintext is the
    bearer key; for `aws_sigv4` it is `json.dumps` of the validated payload."""
    # The encryption binds to the row id, so it must be known before the
    # seal (both the update and insert paths share one `credentials`-table AAD).
    credential_id = existing_credential_id or str(uuid7())
    data_enc = await crypto.encrypt(
        conn, workspace_id, plaintext, aad=credential_aad(workspace_id, credential_id)
    )
    if existing_credential_id is not None:
        await conn.execute(
            text(
                "UPDATE credentials SET data_enc = :data, name = :name, type = :type,"
                " updated_at = now() WHERE id = :id AND workspace_id = :ws"
            ),
            {
                "data": data_enc,
                "name": profile_name,
                "type": cred_type,
                "id": existing_credential_id,
                "ws": workspace_id,
            },
        )
        return existing_credential_id
    await conn.execute(
        text(
            "INSERT INTO credentials (id, workspace_id, name, type, data_enc)"
            " VALUES (:id, :ws, :name, :type, :data)"
        ),
        {
            "id": credential_id,
            "ws": workspace_id,
            "name": profile_name,
            "type": cred_type,
            "data": data_enc,
        },
    )
    return credential_id


#: Credential types a model creates, and so may overwrite or delete. Anything
#: else (an `aws_role` connection) is shared: a model only ever points at it.
_MODEL_OWNED_TYPES = ("api_key", "aws_sigv4")


async def _drop_credential(
    conn: AsyncConnection, workspace_id: str, credential_id: str | None
) -> None:
    """Delete a model's own key row. A shared connection is never deleted
    here, whatever the caller passes: the type check is in the statement."""
    if credential_id is not None:
        await conn.execute(
            text(
                "DELETE FROM credentials WHERE id = :id AND workspace_id = :ws"
                " AND type IN ('api_key', 'aws_sigv4')"
            ),
            {"id": credential_id, "ws": workspace_id},
        )


async def _owned_credential(
    conn: AsyncConnection, workspace_id: str, credential_id: str | None
) -> str | None:
    """`credential_id` if the model owns that row (so new keys may overwrite
    it), else `None` (so they go in a new row and the connection is left)."""
    credential_type = await _credential_type(conn, workspace_id, credential_id)
    return credential_id if credential_type in _MODEL_OWNED_TYPES else None


async def _role_connection(
    conn: AsyncConnection, workspace_id: str, connection_id: str, provider: str
) -> str:
    """Validate a `connection_id` for a model: this workspace's own `aws_role`
    connection, on a Bedrock model. Returns the id to point at."""
    if provider != "bedrock":
        raise ApiError(
            422, "validation_error", "Only a Bedrock model can sign in through an AWS role."
        )
    _check_uuid(connection_id, "connection_id")
    credential_type = await _credential_type(conn, workspace_id, connection_id)
    if credential_type is None:
        raise ApiError(422, "validation_error", "That AWS role connection does not exist.")
    if credential_type != "aws_role":
        raise ApiError(422, "validation_error", "connection_id must name an AWS role connection.")
    return connection_id


async def _credential_type(
    conn: AsyncConnection, workspace_id: str, credential_id: str | None
) -> str | None:
    if credential_id is None:
        return None
    row = (
        await conn.execute(
            text("SELECT type FROM credentials WHERE id = :id AND workspace_id = :ws"),
            {"id": credential_id, "ws": workspace_id},
        )
    ).first()
    return None if row is None else str(row.type)


def _guard_bedrock_credential(provider: str, credential_type: str | None) -> None:
    """A Bedrock profile must sign in with this workspace's own AWS identity:
    an AWS role connection, or its own access keys.

    Without either, LiteLLM signs with the host's AWS credential chain — the
    operator's account and bill, not the workspace's. The model layer refuses
    such a call (`tamtree_ai.providers.models.missing_credential`); this stops the profile
    being saved in a shape that can only fail. An AWS role is for Bedrock only:
    its keys must never reach another provider."""
    if provider == "bedrock" and credential_type not in ("aws_sigv4", "aws_role"):
        raise ApiError(
            422,
            "validation_error",
            "A Bedrock model needs an AWS role connection, or your own AWS access key ID"
            " and secret access key.",
        )
    if provider != "bedrock" and credential_type == "aws_role":
        raise ApiError(
            422, "validation_error", "Only a Bedrock model can sign in through an AWS role."
        )


def _one_credential(api_key: Any, aws_credential: Any, connection_id: Any) -> None:
    given = [value for value in (api_key, aws_credential, connection_id) if value is not None]
    if len(given) > 1:
        raise ApiError(
            422,
            "validation_error",
            "provide only one of api_key, aws_credential or connection_id",
        )


def _guard_chat_only_default(is_default: bool, modality: str) -> None:
    """Only a chat model may be the workspace default.

    The default is what every caller falls back to when it names no profile, and
    it carries no modality of its own — so an embedding profile sitting there
    means an embedding model answering chat calls, and (before the Embedding
    collection existed) a chat model answering embedding ones. Callers that want
    a non-chat model reach for a collection now; this keeps the one shared
    fallback in the one shape it can safely be."""
    if is_default and modality != "chat":
        raise ApiError(
            422,
            "validation_error",
            "Only a chat model can be the workspace default."
            " Put embedding and rerank models in a model collection instead.",
        )


async def _clear_default(conn: AsyncConnection, workspace_id: str) -> None:
    await conn.execute(
        text(
            "UPDATE model_profiles SET is_default = false WHERE workspace_id = :ws AND is_default"
        ),
        {"ws": workspace_id},
    )


# -- pricing (global price book; declared before /{profile_id}) ---------------


@models_router.get("/pricing")
async def list_pricing(ctx: WorkspaceDep, deps: DepsDep) -> ModelPricingPage:
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, provider, model, input_per_1k, output_per_1k, source,"
                    " updated_at FROM model_pricing ORDER BY provider, model"
                )
            )
        ).all()
    return ModelPricingPage(
        items=[ModelPricingOut(**{**dict(row._mapping), "id": str(row.id)}) for row in rows]
    )


# What the price book is *missing*, read off the ledger rather than
# guessed at. `cost_bands.UNPRICED_PREDICATE` is the same definition the spend
# rollups count with, so the number on the dashboard ("6 calls could not be
# priced") and the rows on this screen can never disagree — which was the point
# of putting that predicate in one place.
#
# Grouped by `(provider, model)`, because that pair is exactly the key of the
# `model_pricing` row the operator has to add. An empty provider or model is
# excluded: nothing recorded what was called, so there is no row to add and
# listing it would be an action item nobody can complete.
_UNPRICED_MODELS = (
    "SELECT provider, model, COUNT(*) AS calls,"
    " COALESCE(SUM(tokens_in), 0) AS tokens_in,"
    " COALESCE(SUM(tokens_out), 0) AS tokens_out,"
    " MAX(created_at) AS last_seen_at"
    " FROM usage_ledger"
    " WHERE workspace_id = :ws"
    "   AND created_at >= now() - make_interval(days => :days)"
    "   AND provider <> '' AND model <> ''"
    f"   AND ({UNPRICED_PREDICATE.format(p='')})"
    " GROUP BY provider, model"
    " ORDER BY calls DESC, provider, model"
    " LIMIT 100"
)


@models_router.get("/pricing/unpriced")
async def list_unpriced_models(
    ctx: WorkspaceDep, deps: DepsDep, days: int = Query(30, ge=1, le=365)
) -> UnpricedModelPage:
    """The models this workspace ran and could not price.

    Declared before `/pricing/{pricing_id}` for the same reason the pricing
    routes precede `/{profile_id}`: "unpriced" would otherwise parse as an id
    and 422 on the uuid check.

    Workspace-scoped, unlike the price book itself — the *book* is global, but
    "which models do **I** need to price" is a question about this workspace's
    own traffic.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(text(_UNPRICED_MODELS), {"ws": ctx.workspace_id, "days": days})
        ).all()
    return UnpricedModelPage(
        window_days=days,
        items=[
            UnpricedModel(
                provider=row.provider,
                model=row.model,
                calls=int(row.calls),
                tokens_in=int(row.tokens_in),
                tokens_out=int(row.tokens_out),
                last_seen_at=row.last_seen_at,
            )
            for row in rows
        ],
    )


@models_router.post("/pricing", status_code=201)
async def create_pricing(
    body: ModelPricingCreate, ctx: WorkspaceDep, deps: DepsDep
) -> ModelPricingOut:
    """Add a rate for a model the book has never heard of.

    Until this existed the `listed` rung was only reachable for models
    migration 0005 happened to seed, so a workspace running anything else could
    watch its unpriced count climb and do nothing about it.

    `ON CONFLICT DO NOTHING` and a 409 rather than an upsert: the book is
    global and shared, so silently overwriting a rate someone else negotiated
    is the one outcome worth an error. The existing row is edited through PUT.
    """
    provider, model = body.provider.strip(), body.model.strip()
    if not provider or not model:
        raise ApiError(422, "validation_error", "provider and model cannot be blank")
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO model_pricing (provider, model, input_per_1k, output_per_1k)"
                    " VALUES (:provider, :model, :input, :output)"
                    " ON CONFLICT (provider, model) DO NOTHING"
                    " RETURNING id, provider, model, input_per_1k, output_per_1k, source,"
                    " updated_at"
                ),
                {
                    "provider": provider,
                    "model": model,
                    "input": body.input_per_1k,
                    "output": body.output_per_1k,
                },
            )
        ).first()
    if row is None:
        raise ApiError(409, "conflict", f"{provider}/{model} is already priced")
    return ModelPricingOut(**{**dict(row._mapping), "id": str(row.id)})


@models_router.delete("/pricing/{pricing_id}", status_code=204)
async def delete_pricing(pricing_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    """Remove a rate.

    Deleting a row does not un-price the calls it already priced — a
    `usage_ledger` row keeps the `cost_usd` and `cost_source` it was written
    with, deliberately (a ledger is a record of what was charged, not a
    view over the current book). It changes what *future* calls resolve to,
    which drops them a rung to `catalog` or to `unpriced`.
    """
    _check_uuid(pricing_id, "pricing id")
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text("DELETE FROM model_pricing WHERE id = :id RETURNING id"),
                {"id": pricing_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"pricing row {pricing_id} not found")
    return Response(status_code=204)


@models_router.put("/pricing/{pricing_id}")
async def update_pricing(
    pricing_id: str, body: ModelPricingUpdate, ctx: WorkspaceDep, deps: DepsDep
) -> ModelPricingOut:
    """Operator edit of one price-book row — edits stick (the 0005 seed
    never resets them)."""
    _check_uuid(pricing_id, "pricing id")
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    # An operator editing a catalog row is claiming it —
                    # otherwise the next scheduled refresh would silently undo
                    # the edit and the screen would look like it had failed.
                    "UPDATE model_pricing SET input_per_1k = :input, output_per_1k = :output,"
                    " source = 'operator', updated_at = now() WHERE id = :id"
                    " RETURNING id, provider, model, input_per_1k, output_per_1k, source,"
                    " updated_at"
                ),
                {"input": body.input_per_1k, "output": body.output_per_1k, "id": pricing_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"pricing row {pricing_id} not found")
    return ModelPricingOut(**{**dict(row._mapping), "id": str(row.id)})


# -- model profiles -----------------------------------------------------------


@models_router.get("")
async def list_profiles(
    ctx: WorkspaceDep, deps: DepsDep, modality: str | None = None
) -> ModelProfilePage:
    """Every profile, or only those of one modality.

    Filtered server-side rather than in each caller because the KB embedding
    picker's whole job is to offer nothing that cannot embed — a client-side
    filter would still ship the chat profiles to a page that must not show them,
    and every new picker would reimplement the same predicate.
    """
    if modality is not None and modality not in MODALITIES:
        raise ApiError(422, "validation_error", f"modality must be one of {', '.join(MODALITIES)}")
    where = "p.workspace_id = :ws" + (" AND p.modality = :modality" if modality else "")
    params: dict[str, Any] = {"ws": ctx.workspace_id}
    if modality:
        params["modality"] = modality
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(text(f"{_PROFILE_SELECT} WHERE {where} ORDER BY p.name"), params)
        ).all()
        memberships = await _memberships(conn, ctx.workspace_id, [str(row.id) for row in rows])
    return ModelProfilePage(items=[_profile_out(row, memberships.get(str(row.id))) for row in rows])


@models_router.post("", status_code=201)
async def create_profile(
    body: ModelProfileCreate, ctx: WorkspaceDep, deps: DepsDep
) -> ModelProfileOut:
    _one_credential(body.api_key or None, body.aws_credential or None, body.connection_id or None)
    _reject_aws_params(body.params)
    _validate_base_url(body.params)
    _guard_chat_only_default(body.is_default, body.modality)
    _guard_bedrock_credential(
        body.provider,
        "aws_role"
        if body.connection_id
        else "aws_sigv4"
        if body.aws_credential
        else "api_key"
        if body.api_key
        else None,
    )
    profile_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        await _check_name_free(conn, ctx.workspace_id, body.name)
        credential_id = None
        if body.connection_id:
            credential_id = await _role_connection(
                conn, ctx.workspace_id, body.connection_id, body.provider
            )
        elif body.api_key:
            credential_id = await _store_model_credential(
                conn, _crypto(deps), ctx.workspace_id, body.name, body.api_key, "api_key", None
            )
        elif body.aws_credential:
            plaintext = _validate_aws_credential(body.aws_credential)
            credential_id = await _store_model_credential(
                conn, _crypto(deps), ctx.workspace_id, body.name, plaintext, "aws_sigv4", None
            )
        if body.is_default:
            await _clear_default(conn, ctx.workspace_id)
        await conn.execute(
            text(
                "INSERT INTO model_profiles"
                " (id, workspace_id, name, provider, model, params, credential_id,"
                "  is_default, modality)"
                " VALUES (:id, :ws, :name, :provider, :model, CAST(:params AS jsonb),"
                " :credential_id, :is_default, :modality)"
            ),
            {
                "id": profile_id,
                "ws": ctx.workspace_id,
                "name": body.name,
                "provider": body.provider,
                "model": body.model,
                "params": json.dumps(body.params),
                "credential_id": credential_id,
                "is_default": body.is_default,
                "modality": body.modality,
            },
        )
        await _apply_memberships(
            conn, ctx.workspace_id, profile_id, body.modality, body.collection_ids
        )
        row = await _fetch_profile(conn, ctx.workspace_id, profile_id)
        memberships = await _memberships(conn, ctx.workspace_id, [profile_id])
    return _profile_out(row, memberships.get(profile_id))


@models_router.put("/{profile_id}")
async def update_profile(
    profile_id: str, body: ModelProfileUpdate, ctx: WorkspaceDep, deps: DepsDep
) -> ModelProfileOut:
    _one_credential(body.api_key, body.aws_credential, body.connection_id)
    _reject_aws_params(body.params)
    _validate_base_url(body.params)
    async with _tx(deps, ctx.workspace_id) as conn:
        current = await _fetch_profile(conn, ctx.workspace_id, profile_id)
        # Effective, not submitted: a body that flips only `is_default` still has
        # to be judged against the modality already stored, and one that flips
        # only `modality` against the default flag already stored.
        _guard_chat_only_default(
            current.is_default if body.is_default is None else body.is_default,
            str(current.modality) if body.modality is None else body.modality,
        )
        name = body.name if body.name is not None else current.name
        if body.name is not None:
            await _check_name_free(conn, ctx.workspace_id, body.name, exclude_id=profile_id)

        credential_id = str(current.credential_id) if current.credential_id else None
        provider = body.provider or current.provider
        removing = body.api_key == "" or body.aws_credential == {} or body.connection_id == ""
        # Judged on the effective provider and credential, like the default
        # guard above: a rename of a keyless Bedrock profile is refused too.
        if removing:
            effective_credential_type = None
        elif body.connection_id is not None:
            effective_credential_type = "aws_role"
        elif body.api_key is not None:
            effective_credential_type = "api_key"
        elif body.aws_credential is not None:
            effective_credential_type = "aws_sigv4"
        else:
            effective_credential_type = await _credential_type(
                conn, ctx.workspace_id, credential_id
            )
        _guard_bedrock_credential(provider, effective_credential_type)
        # A shared connection is never overwritten: new keys for a model that
        # pointed at one go in a new row of the model's own.
        owned_id = await _owned_credential(conn, ctx.workspace_id, credential_id)
        if removing:
            await _drop_credential(conn, ctx.workspace_id, owned_id)
            credential_id = None
        elif body.connection_id is not None:
            connection_id = await _role_connection(
                conn, ctx.workspace_id, body.connection_id, provider
            )
            if connection_id != credential_id:
                await _drop_credential(conn, ctx.workspace_id, owned_id)
            credential_id = connection_id
        elif body.api_key is not None:
            credential_id = await _store_model_credential(
                conn, _crypto(deps), ctx.workspace_id, name, body.api_key, "api_key", owned_id
            )
        elif body.aws_credential is not None:
            plaintext = _validate_aws_credential(body.aws_credential)
            credential_id = await _store_model_credential(
                conn, _crypto(deps), ctx.workspace_id, name, plaintext, "aws_sigv4", owned_id
            )

        if body.is_default:
            await _clear_default(conn, ctx.workspace_id)
        await conn.execute(
            text(
                "UPDATE model_profiles SET"
                " name = :name,"
                " provider = COALESCE(:provider, provider),"
                " model = COALESCE(:model, model),"
                " params = COALESCE(CAST(:params AS jsonb), params),"
                " credential_id = :credential_id,"
                " is_default = COALESCE(:is_default, is_default),"
                " modality = COALESCE(:modality, modality),"
                " updated_at = now()"
                " WHERE id = :id AND workspace_id = :ws"
            ),
            {
                "name": name,
                "provider": body.provider,
                "model": body.model,
                "params": None if body.params is None else json.dumps(body.params),
                "credential_id": credential_id,
                "is_default": body.is_default,
                "modality": body.modality,
                "id": profile_id,
                "ws": ctx.workspace_id,
            },
        )
        # Against the *effective* modality, not the submitted one — a request
        # that flips only `modality` still has to be judged against the
        # membership already stored, or a profile could be turned into an
        # embedding model while sitting in a chat collection.
        effective_modality = str(current.modality) if body.modality is None else body.modality
        if body.collection_ids is not None:
            await _apply_memberships(
                conn, ctx.workspace_id, profile_id, effective_modality, body.collection_ids
            )
        elif body.modality is not None and body.modality != str(current.modality):
            stale = await _memberships(conn, ctx.workspace_id, [profile_id])
            if stale.get(profile_id):
                raise ApiError(
                    422,
                    "modality_mismatch",
                    "this model is in a collection of its current kind — remove it from"
                    " its collections, or send the collections it should be in, before"
                    " changing what the model is for.",
                )
        row = await _fetch_profile(conn, ctx.workspace_id, profile_id)
        memberships = await _memberships(conn, ctx.workspace_id, [profile_id])
    return _profile_out(row, memberships.get(profile_id))


@models_router.delete("/{profile_id}", status_code=204)
async def delete_profile(profile_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch_profile(conn, ctx.workspace_id, profile_id)
        # The FK is ON DELETE SET NULL — remove the orphaned key material too.
        # A shared AWS role connection is not orphaned: `_drop_credential`
        # leaves it.
        credential_id = str(row.credential_id) if row.credential_id else None
        await conn.execute(
            text("DELETE FROM model_profiles WHERE id = :id AND workspace_id = :ws"),
            {"id": profile_id, "ws": ctx.workspace_id},
        )
        await _drop_credential(conn, ctx.workspace_id, credential_id)
    return Response(status_code=204)


@models_router.post("/{profile_id}/test")
async def test_profile(profile_id: str, ctx: WorkspaceDep, deps: DepsDep) -> TestConnectionResult:
    """The models-page "Test connection" button. The probe runs **on a worker**:
    `api` holds no provider credentials, so it only validates the
     profile row exists, then drives `TestConnectionWorkflow` on `tq-crew`, which
     resolves + decrypts the credential inside the worker. Provider `fake`
     short-circuits here — it is the mock seam itself, nothing to probe."""
    async with _tx(deps, ctx.workspace_id) as conn:
        # Existence check only — no decrypt in the api process.
        row = await _fetch_profile(conn, ctx.workspace_id, profile_id)
        if row.provider == FAKE_PROVIDER:
            return TestConnectionResult(ok=True, message="connected", latency_ms=0)

    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")

    from tamtree_engine.runtime import TQ_CREW
    from tamtree_engine.temporal import TestConnectionInput, TestConnectionWorkflow
    from temporalio.client import WorkflowFailureError
    from temporalio.service import RPCError

    try:
        result = await deps.temporal.execute_workflow(
            TestConnectionWorkflow.run,
            TestConnectionInput(workspace_id=ctx.workspace_id, profile_id=profile_id),
            id=f"model-test-{profile_id}-{uuid7()}",
            task_queue=TQ_CREW,
            execution_timeout=timedelta(seconds=15),
        )
    except (WorkflowFailureError, RPCError, TimeoutError):
        # No worker is polling tq-crew (or it did not answer in time): the
        # workflow hits its execution timeout. Surface it as a friendly result,
        # not a 500 — the UI shows the provider/probe message in plain language.
        return TestConnectionResult(
            ok=False, message="worker did not respond — is a worker running?", latency_ms=0
        )
    return TestConnectionResult(ok=result.ok, message=result.message, latency_ms=result.latency_ms)
