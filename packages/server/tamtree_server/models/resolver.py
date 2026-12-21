"""Worker-side model-profile source: the engine's `ModelResolver` seam
backed by `model_profiles` + `credentials`. The worker connects as
the engine/ai role — SELECT on both tables plus `workspace_keys` (migration
0006) — and decrypts the API key here so AI nodes receive a ready-to-use
profile dict and never touch the credential store themselves."""

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_ai.providers.aws_role_credentials import AwsRoleReference, register_aws_role_source

# The profile shape only: `tamtree_ai.providers.models` (litellm) loads on the first
# probe or model call, not when a worker boots. A worker that never
# calls a model never loads litellm.
from tamtree_ai.providers.model_types import ModelProfile
from tamtree_plugin_sdk import AwsCredentials, NodeConfigurationError, StepExecutionError

from tamtree_server.auth.crypto import EnvelopeCrypto, credential_aad
from tamtree_server.credentials.builtin_types import aws_credential_params
from tamtree_server.db.tenant import set_tenant

__all__ = ["MODELS_SESSION_NAME", "PostgresModelResolver", "bedrock_role_keys"]

#: What a Bedrock model's role session is called in the customer's CloudTrail.
MODELS_SESSION_NAME = "tamtree-models"

#: STS answers that a retry can fix. `aws_identity` reports every STS failure
#: as `IdentityUnavailable`, so the cause underneath is what tells them apart.
_TRANSIENT_STS_CODES = frozenset(
    {
        "Throttling",
        "ThrottlingException",
        "RequestLimitExceeded",
        "ServiceUnavailable",
        "InternalFailure",
        "InternalError",
        "RequestTimeout",
        "RequestTimeoutException",
    }
)


def _is_transient(error: BaseException) -> bool:
    from botocore.exceptions import (  # type: ignore[import-untyped]
        ClientError,
        ConnectionClosedError,
        ConnectTimeoutError,
        EndpointConnectionError,
        ReadTimeoutError,
    )

    cause = error.__cause__
    if isinstance(cause, ClientError):
        return cause.response.get("Error", {}).get("Code", "") in _TRANSIENT_STS_CODES
    return isinstance(
        cause,
        ConnectionClosedError | ConnectTimeoutError | EndpointConnectionError | ReadTimeoutError,
    )


async def bedrock_role_keys(reference: AwsRoleReference, region: str) -> AwsCredentials:
    """Keys for a role-backed Bedrock call (the hook in `aws_role_credentials`
    asks on every call; `aws_identity` caches them for ~12 minutes).

    Its failures are classified here, at the boundary, the way a Cloud Function
    step's are: a role Tamtree cannot assume (trust policy, External ID, no AWS
    identity to assume from, a role in Tamtree's own account) is a
    `NodeConfigurationError` that is never retried; STS throttling or an
    unreachable endpoint is a `StepExecutionError`, and the step's retry
    setting decides. Either reaches the step as the cascade's last error."""
    from tamtree_nodes.functions.aws_identity import aws_credentials_for
    from tamtree_plugin_sdk import FunctionTrustError, IdentityUnavailable

    fields = {"role_arn": reference.role_arn, "external_id": reference.external_id}
    try:
        return await aws_credentials_for(
            "aws_role", fields, region=region, session_name=MODELS_SESSION_NAME, purpose="models"
        )
    except FunctionTrustError as error:
        raise NodeConfigurationError(f"Bedrock: {error} It needs {error.missing}.") from error
    except IdentityUnavailable as error:
        if _is_transient(error):
            raise StepExecutionError(
                f"Bedrock: AWS could not issue keys just now: {error}."
            ) from error
        raise NodeConfigurationError(
            f"Bedrock: the AWS role connection cannot be used: {error}."
        ) from error


def _register_bedrock_role_source() -> None:
    # The resolver is the only thing that puts a role reference on a profile,
    # so a process that has one can also turn it into keys: api, worker, and
    # any CLI command that resolves models alike.
    register_aws_role_source(bedrock_role_keys)


def _profile_credential(
    credential_type: str | None, credential_id: Any, decrypted: str, params: dict[str, Any]
) -> tuple[str | None, dict[str, str], AwsRoleReference | None]:
    """A decrypted credential as the model layer takes it: a bearer key, SigV4
    params, or (for an `aws_role` connection) a role reference — never keys,
    which the hook fetches per call. A role connection's default region fills
    in only when the model names none of its own, since the connection is
    shared and the region is the model's."""
    if credential_type == "aws_sigv4":
        # AWS keys ride in `credential_params` (merged into the LiteLLM call),
        # not as a bearer `api_key`. Reserved AssumeRole fields are dropped.
        return None, aws_credential_params(json.loads(decrypted)), None
    if credential_type == "aws_role":
        fields = json.loads(decrypted)
        if not params.get("aws_region_name") and str(fields.get("region") or "").strip():
            params["aws_region_name"] = str(fields["region"]).strip()
        reference = AwsRoleReference(
            connection_id=str(credential_id),
            role_arn=str(fields.get("role_arn") or "").strip(),
            external_id=str(fields.get("external_id") or "").strip(),
        )
        return None, {}, reference
    return _bearer_key(decrypted), {}, None


def _bearer_key(decrypted: str) -> str:
    """The key itself, whichever way the row was written: a model profile stores
    the bare string, the Credentials page stores `{"api_key": ...}` (and its
    merge-save rewrites a profile's row that way). Sending the JSON text as the
    bearer key would fail every call with the provider's auth error."""
    if decrypted.lstrip().startswith("{"):
        try:
            parsed = json.loads(decrypted)
        except json.JSONDecodeError:
            return decrypted
        key = parsed.get("api_key") if isinstance(parsed, dict) else None
        if isinstance(key, str):
            return key
    return decrypted


class PostgresModelResolver:
    def __init__(self, db: AsyncEngine, crypto: EnvelopeCrypto) -> None:
        self._db = db
        self._crypto = crypto
        _register_bedrock_role_source()

    async def resolve_profile(
        self, workspace_id: str, name: str | None = None
    ) -> dict[str, Any] | None:
        where = "p.name = :name" if name is not None else "p.is_default"
        async with self._db.begin() as conn:
            await set_tenant(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT p.id, p.name, p.provider, p.model, p.params, p.is_default,"
                        " p.modality,"
                        " p.credential_id, c.data_enc, c.type AS credential_type"
                        " FROM model_profiles p"
                        " LEFT JOIN credentials c ON c.id = p.credential_id"
                        f" WHERE p.workspace_id = :ws AND {where}"
                        " ORDER BY p.created_at, p.id LIMIT 1"
                    ),
                    {"ws": workspace_id, "name": name},
                )
            ).first()
            if row is None:
                return None
            params = dict(row.params or {})
            api_key = None
            credential_params: dict[str, str] = {}
            aws_role = None
            if row.data_enc is not None:
                decrypted = await self._crypto.decrypt(
                    conn,
                    workspace_id,
                    row.data_enc,
                    aad=credential_aad(workspace_id, str(row.credential_id)),
                )
                api_key, credential_params, aws_role = _profile_credential(
                    row.credential_type, row.credential_id, decrypted, params
                )
        return {
            "id": str(row.id),
            "name": row.name,
            "provider": row.provider,
            "model": row.model,
            "params": params,
            "api_key": api_key,
            "credential_params": credential_params,
            "aws_role": aws_role.model_dump() if aws_role is not None else None,
            "is_default": row.is_default,
            # Carried so a *caller* can branch on what the profile is for.
            # The first: a rerank profile reaches a rerank endpoint, a
            # chat profile reaches the chat-scoring fallback, and picking on
            # presence alone would send a chat model somewhere it cannot answer.
            "modality": str(row.modality or "chat"),
        }

    async def test_connection(self, workspace_id: str, profile_id: str) -> dict[str, Any]:
        """The worker-side test-connection probe. Fetch the profile by
        id, decrypt its credential **here** (the worker holds provider keys, not
        `api`), and run one minimal completion. The `fake` provider is
        short-circuited by the caller, so this never probes it."""
        async with self._db.begin() as conn:
            await set_tenant(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT p.id, p.name, p.provider, p.model, p.params, p.is_default,"
                        " p.modality,"
                        " p.credential_id, c.data_enc, c.type AS credential_type"
                        " FROM model_profiles p"
                        " LEFT JOIN credentials c ON c.id = p.credential_id"
                        " WHERE p.workspace_id = :ws AND p.id = :id LIMIT 1"
                    ),
                    {"ws": workspace_id, "id": profile_id},
                )
            ).first()
            if row is None:
                return {"ok": False, "message": "model profile not found", "latency_ms": 0}
            params = dict(row.params or {})
            api_key = None
            credential_params: dict[str, str] = {}
            aws_role = None
            if row.data_enc is not None:
                decrypted = await self._crypto.decrypt(
                    conn,
                    workspace_id,
                    row.data_enc,
                    aad=credential_aad(workspace_id, str(row.credential_id)),
                )
                api_key, credential_params, aws_role = _profile_credential(
                    row.credential_type, row.credential_id, decrypted, params
                )
        profile = ModelProfile(
            id=str(row.id),
            name=row.name,
            provider=row.provider,
            model=row.model,
            params=params,
            api_key=api_key,
            credential_params=credential_params,
            aws_role=aws_role,
            is_default=row.is_default,
            # The probe's *shape* comes from the profile — an embedding
            # model answered with a chat completion fails every time, for a
            # reason that names nothing the user did wrong.
            modality=str(row.modality or "chat"),
        )
        from tamtree_ai.providers.models import test_connection

        return (await test_connection(profile)).model_dump()

    async def resolve_route(
        self,
        workspace_id: str,
        *,
        tier: str | None = None,
        profile_name: str | None = None,
    ) -> list[dict[str, Any]]:
        """The ordered model-profile candidates for one model call.

        Precedence, unchanged from apart from where step 2 reads:

        1. an explicit `profile_name` pins a single profile — a cascade of
           length one; an explicit override never routes and never falls back;
        2. otherwise `tier` — a **model-collection slug** — resolves to that
           collection's members in `position` order. A slug naming no
           collection (deleted, renamed away, stale flow JSON) falls through,
           as does a collection with no members;
        3. failing both, the workspace default is the sole candidate.

        A **non-chat collection yields its head only.** Failing over between
        embedding models produces vectors in an unrelated space at possibly
        identical width; index-side `guard_embedding_drift` catches that
        loudly, but the query side has no such guard, so a silent failover
        there returns plausible nonsense. The head is the collection default
        (position 0), so this is "use the default, do not cascade".

        Each dict is a resolved profile (credential decrypted) — the shape
        `resolve_profile` returns. The list is empty only when an explicit pin
        does not resolve (the caller turns that into an error, as it does for
        `resolve_profile`)."""
        if profile_name:
            profile = await self.resolve_profile(workspace_id, profile_name)
            return [profile] if profile is not None else []
        if tier:
            names, modality = await self._collection_members(workspace_id, tier)
            if names and modality != "chat":
                names = names[:1]
            resolved: list[dict[str, Any]] = []
            for name in names:
                profile = await self.resolve_profile(workspace_id, name)
                if profile is not None:
                    resolved.append(profile)
            if resolved:
                return resolved
        default = await self.resolve_profile(workspace_id, None)
        return [default] if default is not None else []

    async def resolve_builtin(self, workspace_id: str, builtin: str) -> dict[str, Any] | None:
        """The head of a predefined collection (`composer` | `embedding`),
        falling back to the workspace default.

        This is the seam that stops non-chat work resolving a chat model. The
        workspace default carries no modality of its own, so every caller that
        fell back to it for an embedding call could get a chat profile — the
        error migration 0076's docstring names. Such a caller asks for the
        `embedding` collection's head instead, and only reaches the default if
        the workspace never populated one."""
        names, _modality = await self._collection_members(workspace_id, builtin)
        if names:
            profile = await self.resolve_profile(workspace_id, names[0])
            if profile is not None:
                return profile
        return await self.resolve_profile(workspace_id, None)

    async def _collection_members(self, workspace_id: str, slug: str) -> tuple[list[str], str]:
        """A collection's member profile *names* in `position` order, plus the
        collection's modality. Names (not ids) because `resolve_profile` is the
        single place a credential is decrypted, and it keys by name.

        Returns `([], "chat")` for an unknown slug, which the caller cannot
        distinguish from an empty collection — deliberately, since both fall
        through to the workspace default."""
        async with self._db.begin() as conn:
            await set_tenant(conn, workspace_id)
            rows = (
                await conn.execute(
                    text(
                        "SELECT c.modality, p.name"
                        " FROM model_collections c"
                        " LEFT JOIN model_collection_members m ON m.collection_id = c.id"
                        " LEFT JOIN model_profiles p ON p.id = m.profile_id"
                        " WHERE c.workspace_id = :ws AND c.slug = :slug"
                        " ORDER BY m.position"
                    ),
                    {"ws": workspace_id, "slug": slug},
                )
            ).all()
        if not rows:
            return [], "chat"
        return [str(row.name) for row in rows if row.name is not None], str(rows[0].modality)

    async def resolve_pricing(self, provider: str, model: str) -> dict[str, Any] | None:
        """The global price book (`model_pricing` has no
        workspace scope). None when the model is unpriced.

        `source` is added, already translated out of the column's vocabulary
        (`operator`/`catalog`) into the ladder's (`listed`/`catalog`) so no
        caller has to know both. It is an extra key, not a changed one: the
        emitters that take this dict read only the two rates, and a caller that
        ignores `source` gets exactly the behaviour it had before.
        """
        if not provider or not model:
            return None
        async with self._db.begin() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT input_per_1k, output_per_1k, source FROM model_pricing"
                        " WHERE provider = :provider AND model = :model LIMIT 1"
                    ),
                    {"provider": provider, "model": model},
                )
            ).first()
        if row is None:
            return None
        return {
            "input_per_1k": row.input_per_1k,
            "output_per_1k": row.output_per_1k,
            "source": "catalog" if row.source == "catalog" else "listed",
        }
