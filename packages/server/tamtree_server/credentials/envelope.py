"""`EnvelopeEncryptionProvider` — the v1 default `CredentialProvider`.

Absorbs the interim ``crypto.py`` module: same ``workspace_keys`` /
``credentials`` tables and blob layout, registered as ``envelope`` via
``tamtree.credential_providers`` at boot (``configure`` must run first).
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_kernel.ids import uuid7
from tamtree_kernel.registry import unwrap_registrar
from tamtree_plugin_sdk.groups import GROUP_CREDENTIAL_PROVIDERS
from tamtree_plugin_sdk.http_client import SafeHttpClient, credential_auth_headers

from tamtree_server.auth.crypto import EnvelopeCrypto, credential_aad
from tamtree_server.credentials.builtin_types import (
    CREDENTIAL_TYPES,
    CredentialTypeSpec,
    oauth_type_spec,
)
from tamtree_server.db.tenant import set_tenant

if TYPE_CHECKING:
    from tamtree_kernel.registry import PluginRegistry
    from tamtree_plugin_sdk import PluginRegistrar

__all__ = [
    "EnvelopeEncryptionProvider",
    "configure",
    "credential_auth_headers",
    "register",
]

_log = logging.getLogger(__name__)

_engine: AsyncEngine | None = None
_crypto: EnvelopeCrypto | None = None


async def _lock_for_refresh(conn: AsyncConnection, credential_id: str) -> None:
    """One refresh per credential at a time, held until `conn`'s transaction ends."""
    await conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"credential-refresh:{credential_id}"},
    )


def configure(*, engine: AsyncEngine, crypto: EnvelopeCrypto) -> None:
    """Called from API/worker boot before ``registry.discover()``."""
    global _engine, _crypto
    _engine = engine
    _crypto = crypto


def register(registrar: PluginRegistrar) -> None:
    if _engine is None or _crypto is None:
        return
    # The provider resolves OAuth credential types through the registry's
    # lookups, which a plugin's registrar does not offer; this is the
    # application's own code, so it may unwrap.
    registry = unwrap_registrar(registrar)
    registrar.register(
        GROUP_CREDENTIAL_PROVIDERS,
        "envelope",
        EnvelopeEncryptionProvider(_engine, _crypto, registry=registry),
    )


class EnvelopeEncryptionProvider:
    """Postgres-backed envelope encryption."""

    name = "envelope"

    def __init__(
        self,
        engine: AsyncEngine,
        crypto: EnvelopeCrypto,
        *,
        registry: PluginRegistry | None = None,
    ) -> None:
        self._engine = engine
        self._crypto = crypto
        # Held as a *reference*, never snapshotted: `register()` runs during
        # discovery, so the contributed credential types are not all present
        # yet. Resolving lazily in `get()` is what lets a plugin's OAuth type
        # auto-refresh. `None` (tests, direct construction) falls back to the
        # built-ins, which is the earlier behaviour.
        self._registry = registry

    async def get(
        self, workspace_id: str, credential_id: str, *, run_id: str | None = None
    ) -> dict[str, str]:
        async with self._engine.begin() as conn:
            credential_type, data = await self._read(
                conn, workspace_id, credential_id, run_id=run_id
            )
        spec = oauth_type_spec(credential_type, self._registry)
        if spec is not None:
            from tamtree_server.auth.oauth import needs_refresh

            if needs_refresh(data):
                return await self._refresh_serialized(
                    workspace_id, credential_id, spec.client_id_param, run_id=run_id
                )
        return data

    async def _read(
        self,
        conn: AsyncConnection,
        workspace_id: str,
        credential_id: str,
        *,
        run_id: str | None,
        purpose: str | None = None,
    ) -> tuple[str, dict[str, str]]:
        """Decrypt one credential inside `conn`'s transaction, auditing the access."""
        await set_tenant(conn, workspace_id)
        row = (
            await conn.execute(
                text(
                    "SELECT type, data_enc FROM credentials WHERE id = :id AND workspace_id = :ws"
                ),
                {"id": credential_id, "ws": workspace_id},
            )
        ).first()
        if row is None:
            raise KeyError(f"credential {credential_id!r} not found")
        plaintext = await self._crypto.decrypt(
            conn, workspace_id, row.data_enc, aad=credential_aad(workspace_id, credential_id)
        )
        # Every decrypt leaves an access row, keyed by run when
        # the fetch happens on a run's behalf (node ctx.credential()).
        # Same transaction as the read — an unauditable access fails.
        metadata: dict[str, str] = {"type": str(row.type)}
        if run_id is not None:
            metadata["run_id"] = run_id
        if purpose is not None:
            metadata["purpose"] = purpose
        await conn.execute(
            text(
                "INSERT INTO audit_log (workspace_id, actor_role, action,"
                " target_type, target_id, outcome, metadata)"
                " VALUES (:ws, 'system', 'credential.access', 'credential',"
                " :target, 'success', CAST(:metadata AS jsonb))"
            ),
            {"ws": workspace_id, "target": credential_id, "metadata": json.dumps(metadata)},
        )
        try:
            parsed = json.loads(plaintext)
        except json.JSONDecodeError as error:
            # A model profile stores its key as the bare string (models_api
            # `_store_model_credential`), and the Credentials page lists that
            # row like any other. Read it as the type's one field, so the page
            # can show it and merge a new key in instead of failing with a 500.
            if str(row.type) == "api_key":
                return "api_key", {"api_key": plaintext}
            raise ValueError("credential payload is not valid JSON") from error
        if not isinstance(parsed, dict):
            raise ValueError("credential payload must be a JSON object")
        return str(row.type), {str(key): str(value) for key, value in parsed.items()}

    async def _refresh_serialized(
        self,
        workspace_id: str,
        credential_id: str,
        client_id_param: str,
        *,
        run_id: str | None,
    ) -> dict[str, str]:
        """Refresh an OAuth credential's tokens, one refresh per credential at a time.

        Some vendors rotate the refresh token on every use — TikTok retires the
        old one the moment it issues the new. Two steps that read an expiring
        credential at once would both refresh with the same token: one gets an
        error, or worse, the slower write stores a token the vendor has already
        retired and every later run fails until someone reconnects.

        So the refresh holds a transaction-scoped advisory lock keyed on the
        credential, and re-reads the payload once it has it. A step that waited
        finds the token its predecessor just stored, `needs_refresh` is false,
        and the vendor is not called at all. Read, refresh and write share one
        transaction; releasing between them is the race this closes.

        The vendor call runs with the lock and a pooled connection held — bounded
        by the HTTP client's timeout, and only ever on the rare expiring read.
        """
        from tamtree_server.auth.oauth import maybe_refresh_oauth_tokens
        from tamtree_server.platform.settings import Settings

        settings = Settings()
        async with self._engine.begin() as conn:
            await _lock_for_refresh(conn, credential_id)
            _, data = await self._read(
                conn, workspace_id, credential_id, run_id=run_id, purpose="oauth_refresh"
            )
            refreshed = await maybe_refresh_oauth_tokens(
                data,
                block_private=settings.egress_block_private_effective(),
                client_id_param=client_id_param,
            )
            if refreshed != data:
                await self._write(conn, workspace_id, credential_id, refreshed)
        return refreshed

    async def refresh(
        self,
        workspace_id: str,
        credential_id: str,
        *,
        rejected: dict[str, str],
        run_id: str | None = None,
    ) -> dict[str, str] | None:
        """Refresh after the vendor refused a token `expires_at` called good —
        revoked, cut short, or a clock that disagrees (2.5.0).

        `None` when there is nothing newer to give: not an OAuth type, no
        refresh token, or the IdP refused the refresh (a Google testing-mode
        grant past its seven days) — the node then asks for a reconnect.

        Under `_refresh_serialized`'s lock, and for its reason: a step that
        finds a different access token stored than the one refused takes it
        without calling the vendor. TikTok retires a refresh token on use, so a
        second refresh for the same refusal would break the credential.
        """
        from tamtree_server.auth.oauth import maybe_refresh_oauth_tokens
        from tamtree_server.platform.settings import Settings

        async with self._engine.begin() as conn:
            await _lock_for_refresh(conn, credential_id)
            credential_type, data = await self._read(
                conn, workspace_id, credential_id, run_id=run_id, purpose="oauth_refresh"
            )
            if data.get("access_token", "") != rejected.get("access_token", ""):
                return data
            spec = oauth_type_spec(credential_type, self._registry)
            if spec is None:
                return None
            try:
                refreshed = await maybe_refresh_oauth_tokens(
                    data,
                    block_private=Settings().egress_block_private_effective(),
                    client_id_param=spec.client_id_param,
                    force=True,
                )
            except httpx.HTTPStatusError as error:
                _log.warning(
                    "credential %s: the IdP refused the refresh (HTTP %s)",
                    credential_id,
                    error.response.status_code,
                )
                return None
            if refreshed == data:
                return None
            await self._write(conn, workspace_id, credential_id, refreshed)
        return refreshed

    async def put(self, workspace_id: str, credential_id: str, data: dict[str, str]) -> None:
        async with self._engine.begin() as conn:
            await self._write(conn, workspace_id, credential_id, data)

    async def _write(
        self, conn: AsyncConnection, workspace_id: str, credential_id: str, data: dict[str, str]
    ) -> None:
        """Encrypt and store `data` inside `conn`'s transaction."""
        blob = json.dumps(data, separators=(",", ":"))
        await set_tenant(conn, workspace_id)
        data_enc = await self._crypto.encrypt(
            conn, workspace_id, blob, aad=credential_aad(workspace_id, credential_id)
        )
        updated = await conn.execute(
            text(
                "UPDATE credentials SET data_enc = :data, updated_at = now()"
                " WHERE id = :id AND workspace_id = :ws"
            ),
            {"data": data_enc, "id": credential_id, "ws": workspace_id},
        )
        if not updated.rowcount:
            raise KeyError(f"credential {credential_id!r} not found")

    async def delete(self, workspace_id: str, credential_id: str) -> None:
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            result = await conn.execute(
                text("DELETE FROM credentials WHERE id = :id AND workspace_id = :ws"),
                {"id": credential_id, "ws": workspace_id},
            )
            if not result.rowcount:
                raise KeyError(f"credential {credential_id!r} not found")

    async def create(
        self,
        conn: AsyncConnection,
        workspace_id: str,
        *,
        name: str,
        type_: str,
        data: dict[str, str],
    ) -> str:
        credential_id = str(uuid7())
        data_enc = await self._crypto.encrypt(
            conn,
            workspace_id,
            json.dumps(data, separators=(",", ":")),
            aad=credential_aad(workspace_id, credential_id),
        )
        await conn.execute(
            text(
                "INSERT INTO credentials (id, workspace_id, name, type, data_enc)"
                " VALUES (:id, :ws, :name, :type, :data)"
            ),
            {
                "id": credential_id,
                "ws": workspace_id,
                "name": name,
                "type": type_,
                "data": data_enc,
            },
        )
        return credential_id


# Hoisted to the SDK so the engine's poll fetch can share it (import-linter
# Rule 1: engine cannot import server); re-exported here for existing callers.


async def test_connection(
    *,
    type_: str,
    data: dict[str, str],
    block_private: bool,
    types: dict[str, CredentialTypeSpec] | None = None,
) -> tuple[bool, str, int]:
    """Best-effort probe for `/api/credentials/{id}/test`.

    `types` is the vocabulary to resolve `type_` against; the API passes the
    merged set so a contributed type is testable and not just storable.
    Defaults to the built-ins for callers that have no registry.
    """
    import time

    spec = (types if types is not None else CREDENTIAL_TYPES).get(type_)
    if spec is None:
        return False, f"unknown credential type {type_!r}", 0
    if type_ == "aws_role":
        # An AWS role has no URL to probe. The test is the trust policy
        # itself — in with this connection's External ID, refused without it.
        from tamtree_nodes.functions.aws_identity import probe_role

        started = time.monotonic()
        role = {
            "role_arn": data.get("role_arn", "").strip(),
            "external_id": data.get("external_id", "").strip(),
            "region": data.get("region", "").strip() or "us-east-1",
        }
        ok, message = await probe_role(**role)
        if ok and data.get("purpose") in ("storage", "all"):
            # A storage (or all-purpose) role also has buckets to reach,
            # which the trust check above says nothing about.
            from tamtree_nodes.functions.aws_identity import probe_buckets

            from tamtree_server.credentials.setup_aws import storage_buckets

            buckets = [name for name in storage_buckets(data).split(",") if name]
            # All's S3 part is optional, so no buckets is nothing to check;
            # a storage role with none is told to list them.
            if buckets or data.get("purpose") == "storage":
                ok, reached = await probe_buckets(**role, buckets=buckets)
                message = f"{message}. {reached[0].upper()}{reached[1:]}"
        return ok, message, int((time.monotonic() - started) * 1000)
    if type_ == "aws_sigv4":
        # Access keys have no URL either: ask AWS whose keys they are.
        from tamtree_nodes.functions.aws_identity import probe_keys

        started = time.monotonic()
        ok, message = await probe_keys(
            data, region=data.get("aws_region_name", "").strip() or "us-east-1"
        )
        return ok, message, int((time.monotonic() - started) * 1000)
    test_url = spec.test_url_field and data.get(spec.test_url_field, "").strip()
    if not test_url:
        required = [field.name for field in spec.fields if field.required and field.secret]
        if all(data.get(name) for name in required):
            return True, "stored — add a test URL to probe live connectivity", 0
        return False, "required secret fields are missing", 0
    if spec.auth_kind == "oauth2" and not data.get("access_token", "").strip():
        return False, "not connected — complete the OAuth flow first", 0
    headers = credential_auth_headers(type_, data, auth_kind=spec.auth_kind)
    started = time.monotonic()
    client = SafeHttpClient(block_private=block_private)
    try:
        response = await client.get(test_url, headers=headers)
        latency_ms = int((time.monotonic() - started) * 1000)
        if response.status_code >= 400:
            return False, f"HTTP {response.status_code}", latency_ms
        return True, "connected", latency_ms
    except Exception as error:
        latency_ms = int((time.monotonic() - started) * 1000)
        return False, str(error), latency_ms
    finally:
        await client.aclose()
