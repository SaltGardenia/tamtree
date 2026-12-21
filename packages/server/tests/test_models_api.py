"""Deferred acceptance (recorded 2026-07-07): the `/api/models` surface
against a real Postgres — profile CRUD with the 409 duplicate-name rule and
default-clearing, the api_key keep/remove/replace semantics with
`has_credential` redaction, the global price book, the fake test-connection
short-circuit — plus the envelope crypto: seal/open round-trip through
`credentials.data_enc` and DEK convergence when two writers race a fresh
workspace."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import EngineSettings, RuntimeContext
from tamtree_engine.runtime import TQ_CREW
from tamtree_engine.temporal import create_worker
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.crypto import CredentialDecryptionError, EnvelopeCrypto, credential_aad
from tamtree_server.auth.session import AuthDeps
from tamtree_server.models.resolver import PostgresModelResolver
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x07" * 32  # test-only root key


@pytest.fixture
def crypto() -> EnvelopeCrypto:
    return EnvelopeCrypto(ROOT_KEY)


@pytest.fixture
def models_app(app_engine: AsyncEngine, crypto: EnvelopeCrypto) -> FastAPI:
    """The models surface needs no worker/Temporal/Redis: session-auth app
    over the tamtree_app role (0006 grants) with the envelope crypto wired."""
    return create_app(
        V1Deps(
            db=app_engine,
            registry=PluginRegistry(),
            workspace_id=str(uuid.uuid4()),  # /v1 bootstrap ws; studio ignores it
            crypto=crypto,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="models-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(models_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    """A session-authenticated client plus its workspace id."""
    async with _session(models_app) as signed_in:
        yield signed_in


@asynccontextmanager
async def _session(app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    """A fresh user on `app`: their session-authenticated client and workspace."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Models Tester",
                "email": f"models-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client, register.json()["workspace_id"]


async def _create(api: httpx.AsyncClient, name: str, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": name,
        "provider": "openai",
        "model": "gpt-test",
        **overrides,
    }
    response = await api.post("/api/models", json=payload, headers=CSRF)
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def _stored_key(
    admin_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
    workspace_id: str,
    profile_id: str,
) -> str | None:
    """Decrypt the profile's credential straight from the DB (superuser
    bypasses RLS; decryption still requires the workspace's DEK)."""
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT c.id AS credential_id, c.data_enc FROM model_profiles p"
                    " JOIN credentials c ON c.id = p.credential_id"
                    " WHERE p.id = :id"
                ),
                {"id": profile_id},
            )
        ).first()
        if row is None:
            return None
        aad = credential_aad(workspace_id, str(row.credential_id))
        return await crypto.decrypt(conn, workspace_id, row.data_enc, aad=aad)


# -- profile CRUD ---------------------------------------------------------------


async def test_profile_crud_roundtrip(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    created = await _create(client, "primary", api_key="sk-test-123", is_default=True)
    assert created["has_credential"] is True
    assert created["is_default"] is True
    assert "api_key" not in created  # redaction: the key never comes back

    listed = (await client.get("/api/models")).json()["items"]
    assert [item["id"] for item in listed] == [created["id"]]

    updated = (
        await client.put(f"/api/models/{created['id']}", json={"model": "gpt-test-2"}, headers=CSRF)
    ).json()
    assert updated["model"] == "gpt-test-2"
    assert updated["has_credential"] is True  # api_key absent = keep

    deleted = await client.delete(f"/api/models/{created['id']}", headers=CSRF)
    assert deleted.status_code == 204
    assert (await client.get("/api/models")).json()["items"] == []
    assert (await client.get(f"/api/models/{uuid.uuid4()}")).status_code in (404, 405)


async def test_duplicate_name_conflicts(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    await _create(client, "taken")
    other = await _create(client, "free")

    duplicate = await client.post(
        "/api/models",
        json={"name": "taken", "provider": "openai", "model": "gpt-test"},
        headers=CSRF,
    )
    assert duplicate.status_code == 409

    rename = await client.put(f"/api/models/{other['id']}", json={"name": "taken"}, headers=CSRF)
    assert rename.status_code == 409
    # Renaming to your own current name is not a collision.
    keep = await client.put(f"/api/models/{other['id']}", json={"name": "free"}, headers=CSRF)
    assert keep.status_code == 200


async def test_default_toggle_clears_previous(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    first = await _create(client, "first", is_default=True)
    second = await _create(client, "second", is_default=True)

    by_name = {item["name"]: item for item in (await client.get("/api/models")).json()["items"]}
    assert by_name["first"]["is_default"] is False
    assert by_name["second"]["is_default"] is True

    flipped = await client.put(
        f"/api/models/{first['id']}", json={"is_default": True}, headers=CSRF
    )
    assert flipped.json()["is_default"] is True
    by_name = {item["name"]: item for item in (await client.get("/api/models")).json()["items"]}
    assert by_name["second"]["is_default"] is False
    assert second["id"] == by_name["second"]["id"]


async def test_api_key_keep_remove_replace(
    api: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
) -> None:
    client, workspace_id = api
    profile = await _create(client, "keyed", api_key="sk-original")
    assert await _stored_key(admin_engine, crypto, workspace_id, profile["id"]) == "sk-original"

    # Absent api_key keeps the stored key.
    kept = (
        await client.put(f"/api/models/{profile['id']}", json={"name": "keyed"}, headers=CSRF)
    ).json()
    assert kept["has_credential"] is True
    assert await _stored_key(admin_engine, crypto, workspace_id, profile["id"]) == "sk-original"

    # A new value replaces it in place.
    replaced = (
        await client.put(
            f"/api/models/{profile['id']}", json={"api_key": "sk-rotated"}, headers=CSRF
        )
    ).json()
    assert replaced["has_credential"] is True
    assert await _stored_key(admin_engine, crypto, workspace_id, profile["id"]) == "sk-rotated"

    # Empty string removes it — and the credentials row goes with it.
    removed = (
        await client.put(f"/api/models/{profile['id']}", json={"api_key": ""}, headers=CSRF)
    ).json()
    assert removed["has_credential"] is False
    async with admin_engine.begin() as conn:
        count = (
            await conn.execute(
                text("SELECT count(*) FROM credentials WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        ).scalar_one()
    assert count == 0


async def test_delete_profile_removes_credential(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    profile = await _create(client, "doomed", api_key="sk-doomed")
    assert (await client.delete(f"/api/models/{profile['id']}", headers=CSRF)).status_code == 204
    async with admin_engine.begin() as conn:
        count = (
            await conn.execute(
                text("SELECT count(*) FROM credentials WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        ).scalar_one()
    assert count == 0


async def test_responses_never_leak_key_material(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    secret = "sk-super-secret-value"
    profile = await _create(client, "leaky?", api_key=secret)
    for response in (
        await client.get("/api/models"),
        await client.put(f"/api/models/{profile['id']}", json={"name": "leaky?"}, headers=CSRF),
    ):
        assert secret not in response.text


# -- Aws_sigv4 per-workspace Bedrock credential -------------------------


async def _stored_credential(
    admin_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
    workspace_id: str,
    profile_id: str,
) -> tuple[str, str] | None:
    """The (type, decrypted-plaintext) of a profile's credential row."""
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT c.id AS credential_id, c.type, c.data_enc FROM model_profiles p"
                    " JOIN credentials c ON c.id = p.credential_id"
                    " WHERE p.id = :id"
                ),
                {"id": profile_id},
            )
        ).first()
        if row is None:
            return None
        aad = credential_aad(workspace_id, str(row.credential_id))
        return row.type, await crypto.decrypt(conn, workspace_id, row.data_enc, aad=aad)


async def test_aws_credential_stores_and_resolves(
    api: tuple[httpx.AsyncClient, str],
    app_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
) -> None:
    client, workspace_id = api
    profile = await _create(
        client,
        "bedrock",
        provider="bedrock",
        model="us.anthropic.claude-sonnet-4-5-20250929-v1:0",
        is_default=True,
        aws_credential={
            "aws_access_key_id": "AKIATEST",
            "aws_secret_access_key": "shhh-secret",
            "aws_session_token": "sess-tok",
            "aws_region_name": "us-east-1",
        },
    )
    assert profile["has_credential"] is True
    assert "aws_secret_access_key" not in json.dumps(profile)  # never echoed back

    # Stored as a single aws_sigv4 credential row holding the JSON payload.
    stored = await _stored_credential(admin_engine, crypto, workspace_id, profile["id"])
    assert stored is not None
    cred_type, plaintext = stored
    assert cred_type == "aws_sigv4"
    assert json.loads(plaintext)["aws_session_token"] == "sess-tok"

    # The resolver returns runtime SigV4 params only — no bearer api_key.
    resolver = PostgresModelResolver(app_engine, crypto)
    resolved = await resolver.resolve_profile(workspace_id, "bedrock")
    assert resolved is not None
    assert resolved["api_key"] is None
    assert resolved["credential_params"] == {
        "aws_access_key_id": "AKIATEST",
        "aws_secret_access_key": "shhh-secret",
        "aws_session_token": "sess-tok",
        "aws_region_name": "us-east-1",
    }


async def test_aws_credential_and_api_key_rejected(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    response = await client.post(
        "/api/models",
        json={
            "name": "both",
            "provider": "bedrock",
            "model": "m",
            "api_key": "sk-x",
            "aws_credential": {"aws_access_key_id": "AKIA", "aws_secret_access_key": "s"},
        },
        headers=CSRF,
    )
    assert response.status_code == 422, response.text


async def test_aws_secret_in_params_rejected(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    # A secret smuggled into plaintext JSONB params is refused; region is allowed.
    bad = await client.post(
        "/api/models",
        json={
            "name": "smuggle",
            "provider": "bedrock",
            "model": "m",
            "params": {"aws_secret_access_key": "leaked"},
        },
        headers=CSRF,
    )
    assert bad.status_code == 422, bad.text
    ok = await client.post(
        "/api/models",
        json={
            "name": "region-ok",
            "provider": "bedrock",
            "model": "m",
            "params": {"aws_region_name": "us-east-1"},
            "aws_credential": {"aws_access_key_id": "AKIA", "aws_secret_access_key": "s"},
        },
        headers=CSRF,
    )
    assert ok.status_code == 201, ok.text


async def test_aws_credential_required_fields(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    # Missing the required secret access key.
    missing = await client.post(
        "/api/models",
        json={
            "name": "incomplete",
            "provider": "bedrock",
            "model": "m",
            "aws_credential": {"aws_access_key_id": "AKIA"},
        },
        headers=CSRF,
    )
    assert missing.status_code == 422, missing.text
    # An unknown field is rejected too.
    unknown = await client.post(
        "/api/models",
        json={
            "name": "extra",
            "provider": "bedrock",
            "model": "m",
            "aws_credential": {
                "aws_access_key_id": "AKIA",
                "aws_secret_access_key": "s",
                "aws_secret_backdoor": "x",
            },
        },
        headers=CSRF,
    )
    assert unknown.status_code == 422, unknown.text
    # So are the retired AssumeRole placeholders: a role is an `aws_role`
    # connection, and keys that did nothing should not look like they do.
    for retired in ("aws_role_arn", "aws_external_id"):
        refused = await client.post(
            "/api/models",
            json={
                "name": f"retired-{retired}",
                "provider": "bedrock",
                "model": "m",
                "aws_credential": {
                    "aws_access_key_id": "AKIA",
                    "aws_secret_access_key": "s",
                    retired: "x",
                },
            },
            headers=CSRF,
        )
        assert refused.status_code == 422, refused.text


async def test_bedrock_without_own_keys_rejected(api: tuple[httpx.AsyncClient, str]) -> None:
    """No fallback to the host's AWS identity: a Bedrock profile is saved with
    the workspace's own key pair or not at all — on create, and on an update
    that would leave it keyless (switching an unkeyed profile to Bedrock)."""
    client, _ = api
    keyless = await client.post(
        "/api/models",
        json={"name": "keyless", "provider": "bedrock", "model": "m"},
        headers=CSRF,
    )
    assert keyless.status_code == 422, keyless.text
    assert "AWS access key" in keyless.text
    bearer = await client.post(
        "/api/models",
        json={"name": "bearer", "provider": "bedrock", "model": "m", "api_key": "sk-x"},
        headers=CSRF,
    )
    assert bearer.status_code == 422, bearer.text

    profile = await _create(client, "switch")  # openai, no key
    switched = await client.put(
        f"/api/models/{profile['id']}", json={"provider": "bedrock"}, headers=CSRF
    )
    assert switched.status_code == 422, switched.text


async def test_aws_credential_removal(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    profile = await _create(
        client,
        "bedrock-drop",
        provider="bedrock",
        model="m",
        aws_credential={"aws_access_key_id": "AKIA", "aws_secret_access_key": "s"},
    )
    # A Bedrock profile cannot drop its keys — it would be left calling with none.
    refused = await client.put(
        f"/api/models/{profile['id']}", json={"aws_credential": {}}, headers=CSRF
    )
    assert refused.status_code == 422, refused.text
    # Moving off Bedrock in the same request can.
    removed = (
        await client.put(
            f"/api/models/{profile['id']}",
            json={"provider": "openai", "aws_credential": {}},
            headers=CSRF,
        )
    ).json()
    assert removed["has_credential"] is False
    async with admin_engine.begin() as conn:
        count = (
            await conn.execute(
                text("SELECT count(*) FROM credentials WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        ).scalar_one()
    assert count == 0


async def test_aws_credential_cross_workspace_decrypt_fails(
    api: tuple[httpx.AsyncClient, str],
    app_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
) -> None:
    """An aws_sigv4 ciphertext is AAD-bound to its workspace DEK —
    decrypting it under a different workspace's context fails."""
    client, workspace_id = api
    profile = await _create(
        client,
        "bedrock-bound",
        provider="bedrock",
        model="m",
        aws_credential={"aws_access_key_id": "AKIA", "aws_secret_access_key": "s"},
    )
    stored = await _stored_credential(admin_engine, crypto, workspace_id, profile["id"])
    assert stored is not None
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT c.data_enc FROM model_profiles p"
                    " JOIN credentials c ON c.id = p.credential_id WHERE p.id = :id"
                ),
                {"id": profile["id"]},
            )
        ).first()
    assert row is not None
    other_workspace = await _fresh_workspace(admin_engine)
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": other_workspace}
        )
        # Give the other workspace its own DEK, then try to open the foreign
        # blob under it — the AAD binding (its workspace id) makes it fail.
        await crypto.encrypt(conn, other_workspace, "seed")
        with pytest.raises(CredentialDecryptionError):
            await crypto.decrypt(conn, other_workspace, row.data_enc)


# -- price book -------------------------------------------------------------------


async def test_pricing_seeded_and_editable(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    items = (await client.get("/api/models/pricing")).json()["items"]
    assert items, "migration 0005 should have seeded the global price book"

    target = items[0]
    updated = (
        await client.put(
            f"/api/models/pricing/{target['id']}",
            json={"input_per_1k": "1.25", "output_per_1k": "2.5"},
            headers=CSRF,
        )
    ).json()
    assert float(updated["input_per_1k"]) == 1.25
    assert float(updated["output_per_1k"]) == 2.5

    missing = await client.put(
        f"/api/models/pricing/{uuid.uuid4()}",
        json={"input_per_1k": "1", "output_per_1k": "1"},
        headers=CSRF,
    )
    assert missing.status_code == 404


async def test_pricing_add_and_remove(api: tuple[httpx.AsyncClient, str]) -> None:
    """The `listed` rung is only reachable for models the book knows, so
    until a workspace could *add* one, an unpriced model stayed unpriced."""
    client, _ = api
    created = await client.post(
        "/api/models/pricing",
        json={
            "provider": "acme",
            "model": "acme-large",
            "input_per_1k": "0.004",
            "output_per_1k": "0.02",
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    row = created.json()
    assert (row["provider"], row["model"]) == ("acme", "acme-large")

    listed = (await client.get("/api/models/pricing")).json()["items"]
    assert any(item["id"] == row["id"] for item in listed)

    removed = await client.delete(f"/api/models/pricing/{row['id']}", headers=CSRF)
    assert removed.status_code == 204
    after = (await client.get("/api/models/pricing")).json()["items"]
    assert all(item["id"] != row["id"] for item in after)

    missing = await client.delete(f"/api/models/pricing/{uuid.uuid4()}", headers=CSRF)
    assert missing.status_code == 404


async def test_pricing_add_refuses_to_overwrite_an_existing_rate(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """The book is global and shared. Silently replacing a rate somebody else
    negotiated is the one outcome worth a 409 rather than an upsert."""
    client, _ = api
    payload = {
        "provider": "acme",
        "model": "acme-dup",
        "input_per_1k": "0.004",
        "output_per_1k": "0.02",
    }
    first = await client.post("/api/models/pricing", json=payload, headers=CSRF)
    assert first.status_code == 201, first.text
    try:
        clash = await client.post(
            "/api/models/pricing",
            json={**payload, "input_per_1k": "9.99"},
            headers=CSRF,
        )
        assert clash.status_code == 409
        # And the original rate is untouched.
        items = (await client.get("/api/models/pricing")).json()["items"]
        kept = next(i for i in items if i["model"] == "acme-dup")
        assert float(kept["input_per_1k"]) == 0.004
    finally:
        await client.delete(f"/api/models/pricing/{first.json()['id']}", headers=CSRF)


async def test_unpriced_models_lists_what_the_book_is_missing(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """The panel that turns "6 calls could not be priced" into a list of
    rows to add. Counted with `cost_bands.UNPRICED_PREDICATE`, the same
    definition the spend rollups use — the two must never disagree."""
    client, workspace_id = api
    async with admin_engine.begin() as conn:
        for tokens_in, source, cost in ((10, "unpriced", None), (20, "unpriced", None)):
            await conn.execute(
                text(
                    "INSERT INTO usage_ledger (workspace_id, node_id, provider, model,"
                    " tokens_in, tokens_out, cost_usd, cost_source)"
                    " VALUES (:ws, :node, 'acme', 'acme-large', :tin, 5, :cost, :source)"
                ),
                {
                    "ws": workspace_id,
                    "node": f"guardrail:x:{tokens_in}",
                    "tin": tokens_in,
                    "cost": cost,
                    "source": source,
                },
            )
        # A priced row on another model must not appear as a hole in the book.
        await conn.execute(
            text(
                "INSERT INTO usage_ledger (workspace_id, node_id, provider, model,"
                " tokens_in, tokens_out, cost_usd, cost_source)"
                " VALUES (:ws, 'guardrail:y:1', 'acme', 'acme-priced', 100, 10, 0.5, 'listed')"
            ),
            {"ws": workspace_id},
        )

    body = (await client.get("/api/models/pricing/unpriced")).json()
    models = {item["model"]: item for item in body["items"]}
    assert "acme-priced" not in models
    hole = models["acme-large"]
    assert hole["calls"] == 2
    assert hole["tokens_in"] == 30
    assert hole["provider"] == "acme"


async def test_unpriced_route_is_not_parsed_as_a_pricing_id(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """`/pricing/unpriced` is declared ahead of `/pricing/{pricing_id}`; without
    that ordering it 422s on the uuid check instead of answering."""
    client, _ = api
    assert (await client.get("/api/models/pricing/unpriced")).status_code == 200


# -- test connection ---------------------------------------------------------------


async def test_fake_provider_short_circuits(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    profile = await _create(client, "fake dev", provider="fake", model="fake-model")
    result = (await client.post(f"/api/models/{profile['id']}/test", headers=CSRF)).json()
    # `dim` rides along, `None` for anything that is not an embedding probe.
    assert result == {"ok": True, "message": "connected", "latency_ms": 0, "dim": None}


# -- Test connection routes through a worker ----------------------------


class _FakeProbeResolver:
    """A ModelResolver whose only exercised method is the probe — the worker
    activity calls just `test_connection`; the other seam methods satisfy the
    protocol but are never hit here."""

    async def test_connection(self, workspace_id: str, profile_id: str) -> dict[str, Any]:
        return {"ok": True, "message": "connected", "latency_ms": 7}

    async def resolve_profile(
        self, workspace_id: str, name: str | None = None
    ) -> dict[str, Any] | None:
        return None

    async def resolve_builtin(self, workspace_id: str, builtin: str) -> dict[str, Any] | None:
        return await self.resolve_profile(workspace_id, None)

    async def resolve_route(
        self,
        workspace_id: str,
        *,
        tier: str | None = None,
        profile_name: str | None = None,
    ) -> list[dict[str, Any]]:
        return []

    async def resolve_pricing(self, provider: str, model: str) -> dict[str, Any] | None:
        return None


@pytest.fixture(scope="module")
async def temporal_env() -> AsyncIterator[WorkflowEnvironment]:
    env = await WorkflowEnvironment.start_time_skipping(data_converter=pydantic_data_converter)
    try:
        yield env
    finally:
        await env.shutdown()


@pytest.fixture
async def temporal_api(
    app_engine: AsyncEngine, crypto: EnvelopeCrypto, temporal_env: WorkflowEnvironment
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    """Like the `api` fixture, but with a Temporal client wired so `/test`
    can drive `TestConnectionWorkflow` on `tq-crew`."""
    app = create_app(
        V1Deps(
            db=app_engine,
            registry=PluginRegistry(),
            workspace_id=str(uuid.uuid4()),
            crypto=crypto,
            temporal=temporal_env.client,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="models-test-secret-0123456789abcdef"),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Probe Tester",
                "email": f"probe-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client, register.json()["workspace_id"]


async def test_test_connection_probes_through_worker(
    temporal_api: tuple[httpx.AsyncClient, str], temporal_env: WorkflowEnvironment
) -> None:
    client, _ = temporal_api
    profile = await _create(client, "probed", provider="openai", model="gpt-x", api_key="sk-x")
    ctx = RuntimeContext(
        registry=PluginRegistry(), settings=EngineSettings(), models=_FakeProbeResolver()
    )
    async with create_worker(temporal_env.client, ctx, TQ_CREW):
        result = (await client.post(f"/api/models/{profile['id']}/test", headers=CSRF)).json()
    assert result == {"ok": True, "message": "connected", "latency_ms": 7, "dim": None}


async def test_test_connection_friendly_failure_without_worker(
    temporal_api: tuple[httpx.AsyncClient, str],
) -> None:
    """No worker polls tq-crew: the workflow hits its execution timeout and the
    endpoint returns a friendly result, not a 500 (time-skipping fast-forwards
    the 15s timeout)."""
    client, _ = temporal_api
    profile = await _create(client, "unpolled", provider="openai", model="gpt-x", api_key="sk-x")
    result = (await client.post(f"/api/models/{profile['id']}/test", headers=CSRF)).json()
    assert result["ok"] is False
    assert "worker did not respond" in result["message"]


# -- envelope crypto ---------------------------------------------------------------


async def _fresh_workspace(admin_engine: AsyncEngine) -> str:
    workspace_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :name, :slug)"),
            {"id": workspace_id, "name": "crypto ws", "slug": f"ws-{uuid.uuid4().hex[:10]}"},
        )
    return workspace_id


async def test_crypto_roundtrip_across_instances(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """A blob sealed by one process opens in another sharing the root key —
    the DEK lives in `workspace_keys`, not in process state."""
    workspace_id = await _fresh_workspace(admin_engine)

    async def _with_rls(crypto_call: Any) -> Any:
        async with app_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
            )
            return await crypto_call(conn)

    writer = EnvelopeCrypto(ROOT_KEY)
    blob = await _with_rls(lambda conn: writer.encrypt(conn, workspace_id, "round-trip"))
    assert b"round-trip" not in bytes(blob)
    assert bytes(blob)[0] == 0x01  # versioned layout

    reader = EnvelopeCrypto(ROOT_KEY)
    plain = await _with_rls(lambda conn: reader.decrypt(conn, workspace_id, blob))
    assert plain == "round-trip"

    # A foreign root key cannot unwrap the stored DEK. That is the operational
    # failure, not a tamper one — the wrapped DEK is right there and the fix is
    # a rotation — so it surfaces as CredentialDecryptionError (a 409 naming
    # `tamtree keys rotate-root`), not the bare InvalidTag that used to reach the
    # client as `500 Internal Server Error`.
    with pytest.raises(CredentialDecryptionError, match="rotate-root"):
        await _with_rls(lambda conn: EnvelopeCrypto(b"\x08" * 32).decrypt(conn, workspace_id, blob))


async def test_dek_race_converges(app_engine: AsyncEngine, admin_engine: AsyncEngine) -> None:
    """Two writers hitting a fresh workspace concurrently may both insert a
    DEK row — every reader settles on the earliest active row, so each
    writer's blob decrypts under the other's instance."""
    workspace_id = await _fresh_workspace(admin_engine)

    async def _encrypt(crypto: EnvelopeCrypto, payload: str) -> bytes:
        async with app_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
            )
            return await crypto.encrypt(conn, workspace_id, payload)

    left, right = EnvelopeCrypto(ROOT_KEY), EnvelopeCrypto(ROOT_KEY)
    blob_left, blob_right = await asyncio.gather(_encrypt(left, "left"), _encrypt(right, "right"))

    async with admin_engine.begin() as conn:
        rows = (
            await conn.execute(
                text("SELECT count(*) FROM workspace_keys WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        ).scalar_one()
    assert rows == 1, "the advisory lock should serialize first-writers to one DEK row"

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        # Cross-decrypt: each instance opens the other's blob.
        assert await left.decrypt(conn, workspace_id, blob_right) == "right"
        assert await right.decrypt(conn, workspace_id, blob_left) == "left"
        # And a cold instance agrees with both.
        cold = EnvelopeCrypto(ROOT_KEY)
        assert await cold.decrypt(conn, workspace_id, blob_left) == "left"
        assert await cold.decrypt(conn, workspace_id, blob_right) == "right"


async def test_multiple_active_deks_settle_on_earliest(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """Defense in depth for historic double-inserts: with two active rows,
    every instance deterministically uses the earliest one, so blobs sealed
    by one instance open under any other."""
    workspace_id = await _fresh_workspace(admin_engine)
    seeder = EnvelopeCrypto(ROOT_KEY)

    async def _with_rls(crypto_call: Any) -> Any:
        async with app_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
            )
            return await crypto_call(conn)

    blob = await _with_rls(lambda conn: seeder.encrypt(conn, workspace_id, "settle"))
    async with admin_engine.begin() as conn:  # a later stray active row
        await conn.execute(
            text(
                "INSERT INTO workspace_keys (workspace_id, dek_wrapped, root_key_version,"
                " created_at) VALUES (:ws, :dek, 1, now() + interval '1 hour')"
            ),
            {"ws": workspace_id, "dek": b"\x01" + b"\x00" * 44},
        )
    plain = await _with_rls(lambda conn: EnvelopeCrypto(ROOT_KEY).decrypt(conn, workspace_id, blob))
    assert plain == "settle"


# -- What a profile is for, and where it lives ----------------------------


async def test_a_profile_is_a_chat_profile_unless_it_says_otherwise(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """Migration 0076's default is the honest backfill: every profile made
    before came from a UI that only made chat profiles."""
    client, _ = api
    assert (await _create(client, "legacy"))["modality"] == "chat"
    assert (await _create(client, "embedder", modality="embedding"))["modality"] == "embedding"


async def test_modality_filter_returns_only_that_kind(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """Filtered server-side because the KB embedding picker's whole job is to
    offer nothing that cannot embed — shipping it the chat profiles to hide
    would put the same predicate in every future picker."""
    client, _ = api
    await _create(client, "chatter")
    await _create(client, "embedder", modality="embedding")
    await _create(client, "reranker", modality="rerank")

    embedding = (await client.get("/api/models?modality=embedding")).json()["items"]
    assert [item["name"] for item in embedding] == ["embedder"]
    assert len((await client.get("/api/models")).json()["items"]) == 3


async def test_an_unknown_modality_is_a_clean_422(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    listed = await client.get("/api/models?modality=vision")
    assert listed.status_code == 422, listed.text
    created = await client.post(
        "/api/models",
        json={"name": "x", "provider": "openai", "model": "m", "modality": "vision"},
        headers=CSRF,
    )
    assert created.status_code == 422, created.text


async def test_modality_is_editable_and_survives_an_unrelated_edit(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """A profile created before anyone thought about modality can be relabelled
    rather than recreated — and `COALESCE` means editing the model name does not
    quietly reset it to chat."""
    client, _ = api
    profile = await _create(client, "was-chat")
    promoted = (
        await client.put(
            f"/api/models/{profile['id']}", json={"modality": "embedding"}, headers=CSRF
        )
    ).json()
    assert promoted["modality"] == "embedding"
    renamed = (
        await client.put(f"/api/models/{profile['id']}", json={"model": "other"}, headers=CSRF)
    ).json()
    assert renamed["modality"] == "embedding"


# -- Server-side base-URL validation ------------------------------------


async def test_a_malformed_server_address_is_refused_by_name(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """The field is offered for every non-Bedrock provider now, so a
    typo that used to be impossible to make now fails at call time with a
    provider error naming the model rather than the address. Refused here,
    where the message can name the field."""
    client, _ = api
    for bad in ("localhost:11434", "ftp://example.com", "not a url"):
        response = await client.post(
            "/api/models",
            json={
                "name": f"bad-{bad[:6]}",
                "provider": "openai",
                "model": "m",
                "params": {"base_url": bad},
            },
            headers=CSRF,
        )
        assert response.status_code == 422, f"{bad}: {response.text}"
        assert "base_url" in response.json()["error"]["message"]


async def test_a_good_server_address_rides_through_with_a_key(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """The point: a key and a custom endpoint are not alternatives. An
    OpenAI-compatible embedding gateway needs both."""
    client, _ = api
    created = await _create(
        client,
        "gateway",
        params={"api_base": "https://gateway.example.com/v1"},
        api_key="sk-test",
        modality="embedding",
    )
    assert created["params"]["api_base"] == "https://gateway.example.com/v1"
    assert created["has_credential"] is True


async def test_base_url_validation_also_covers_an_update(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = api
    profile = await _create(client, "editable")
    response = await client.put(
        f"/api/models/{profile['id']}", json={"params": {"base_url": "nope"}}, headers=CSRF
    )
    assert response.status_code == 422, response.text


async def test_only_a_chat_model_can_be_the_workspace_default(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """The workspace default is what every caller falls back to when it names no
    profile, and it carries no modality of its own — so an embedding profile
    sitting there means embedding models answering chat calls and (the bug this
    closes) chat models answering embedding ones. Blocked at all three doors:
    create, flipping the flag, and relabelling a profile that already holds it.
    """
    client, _ = api

    created = await client.post(
        "/api/models",
        json={
            "name": "embed-default",
            "provider": "openai",
            "model": "text-embedding-3",
            "modality": "embedding",
            "is_default": True,
        },
        headers=CSRF,
    )
    assert created.status_code == 422, created.text
    assert "chat model" in created.json()["error"]["message"]

    # Flipping the flag on an existing non-chat profile.
    embedder = await _create(client, "embedder", modality="embedding")
    promoted = await client.put(
        f"/api/models/{embedder['id']}", json={"is_default": True}, headers=CSRF
    )
    assert promoted.status_code == 422, promoted.text

    # Relabelling the profile that already holds the flag — the case a guard
    # reading only the submitted body would wave through.
    chatty = await _create(client, "chatty", is_default=True)
    relabelled = await client.put(
        f"/api/models/{chatty['id']}", json={"modality": "embedding"}, headers=CSRF
    )
    assert relabelled.status_code == 422, relabelled.text

    # And the legitimate moves still work.
    assert (
        await client.put(f"/api/models/{embedder['id']}", json={"modality": "rerank"}, headers=CSRF)
    ).status_code == 200
    assert (
        await client.put(f"/api/models/{chatty['id']}", json={"is_default": True}, headers=CSRF)
    ).status_code == 200


async def _collection(
    client: httpx.AsyncClient, name: str, modality: str = "chat"
) -> dict[str, Any]:
    response = await client.post(
        "/api/model-collections", json={"name": name, "modality": modality}, headers=CSRF
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def _members(client: httpx.AsyncClient, collection_id: str) -> list[str]:
    """The collection's members as profile names, in `position` order — which is
    the thing the ordering rules below are actually about."""
    response = await client.get("/api/model-collections")
    assert response.status_code == 200, response.text
    for collection in response.json()["items"]:
        if collection["id"] == collection_id:
            return [member["name"] for member in collection["members"]]
    raise AssertionError(f"collection {collection_id} not found")


async def test_a_profile_reports_and_edits_its_collections(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """Membership is writable from the model form; **order is not**. The model
    form asks "which collections is this in", the collection page asks "in what
    order" — two homes for membership, one home for the default."""
    client, _ = api
    fast = await _collection(client, "Fast")
    deep = await _collection(client, "Deep")

    joined = await _create(client, "haiku", collection_ids=[fast["id"]])
    assert joined["collection_ids"] == [fast["id"]]
    # And it reads back on the list, not only on the create response.
    listed = (await client.get("/api/models")).json()["items"]
    assert next(p for p in listed if p["name"] == "haiku")["collection_ids"] == [fast["id"]]

    moved = await client.put(
        f"/api/models/{joined['id']}", json={"collection_ids": [deep["id"]]}, headers=CSRF
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["collection_ids"] == [deep["id"]]
    assert await _members(client, fast["id"]) == []


async def test_joining_a_collection_appends_rather_than_taking_the_default(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """Position 0 is the collection's default and a decision made on the
    collection's own page. A model joining from the model form must land at the
    tail — otherwise creating a profile silently re-points every agent routing
    through that collection."""
    client, _ = api
    fast = await _collection(client, "Fast")
    first = await _create(client, "first", collection_ids=[fast["id"]])
    await _create(client, "second", collection_ids=[fast["id"]])

    assert await _members(client, fast["id"]) == ["first", "second"]

    # An unrelated edit to the head must not disturb the order either.
    await client.put(f"/api/models/{first['id']}", json={"model": "gpt-other"}, headers=CSRF)
    assert await _members(client, fast["id"]) == ["first", "second"]


async def test_leaving_a_collection_closes_the_gap_it_left(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """Positions stay dense, head included. Every "the collection's default"
    lookup keys off position 0, so a hole there is a collection that resolves to
    nothing while still listing members."""
    client, _ = api
    fast = await _collection(client, "Fast")
    head = await _create(client, "head", collection_ids=[fast["id"]])
    await _create(client, "middle", collection_ids=[fast["id"]])
    await _create(client, "tail", collection_ids=[fast["id"]])

    dropped = await client.put(
        f"/api/models/{head['id']}", json={"collection_ids": []}, headers=CSRF
    )
    assert dropped.status_code == 200, dropped.text
    assert await _members(client, fast["id"]) == ["middle", "tail"]

    # The survivor really is at position 0, not merely first in the list.
    collections = (await client.get("/api/model-collections")).json()["items"]
    members = next(c for c in collections if c["id"] == fast["id"])["members"]
    assert [m["position"] for m in members] == [0, 1]


async def test_a_profile_cannot_join_a_collection_of_another_kind(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """The same rule `set_members` enforces from the other side. Without it a
    chat model lands in the Embedding collection and reproduces the exact bug
    model collections exist to fix."""
    client, _ = api
    vectors = await _collection(client, "Vectors", modality="embedding")

    refused = await client.post(
        "/api/models",
        json={
            "name": "chatty",
            "provider": "openai",
            "model": "gpt-test",
            "collection_ids": [vectors["id"]],
        },
        headers=CSRF,
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "modality_mismatch"

    embedder = await _create(client, "embedder", modality="embedding")
    joined = await client.put(
        f"/api/models/{embedder['id']}", json={"collection_ids": [vectors["id"]]}, headers=CSRF
    )
    assert joined.status_code == 200, joined.text


async def test_relabelling_a_profile_still_in_a_collection_is_refused(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """The case a guard reading only the submitted body would wave through: no
    `collection_ids` in the request, so nothing looks like a membership change —
    but flipping `modality` would leave a chat collection holding an embedding
    model."""
    client, _ = api
    fast = await _collection(client, "Fast")
    profile = await _create(client, "haiku", collection_ids=[fast["id"]])

    refused = await client.put(
        f"/api/models/{profile['id']}", json={"modality": "embedding"}, headers=CSRF
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "modality_mismatch"

    # Saying where it should go instead is the way through.
    vectors = await _collection(client, "Vectors", modality="embedding")
    moved = await client.put(
        f"/api/models/{profile['id']}",
        json={"modality": "embedding", "collection_ids": [vectors["id"]]},
        headers=CSRF,
    )
    assert moved.status_code == 200, moved.text
    assert await _members(client, fast["id"]) == []


async def test_omitting_collection_ids_leaves_membership_alone(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """Absent means "don't touch", not "clear" — otherwise every rename posted
    by a form that predates this field would empty the profile's collections."""
    client, _ = api
    fast = await _collection(client, "Fast")
    profile = await _create(client, "haiku", collection_ids=[fast["id"]])

    renamed = await client.put(
        f"/api/models/{profile['id']}", json={"name": "haiku-2"}, headers=CSRF
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["collection_ids"] == [fast["id"]]


async def test_an_unknown_collection_is_a_404_not_a_silent_drop(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = api
    refused = await client.post(
        "/api/models",
        json={
            "name": "chatty",
            "provider": "openai",
            "model": "gpt-test",
            "collection_ids": [str(uuid.uuid4())],
        },
        headers=CSRF,
    )
    assert refused.status_code == 404, refused.text


# -- AWS role connections -----------------------------

_ROLE_ARN = "arn:aws:iam::123456789012:role/tamtree-bedrock"


@pytest.fixture
def role_app(app_engine: AsyncEngine, crypto: EnvelopeCrypto) -> FastAPI:
    """`models_app`, plus the credential provider `/api/credentials` writes
    through (a discovered registry), so a test can create the AWS role
    connection a model points at."""
    from tamtree_server.credentials.envelope import configure as configure_credentials

    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4()), crypto=crypto),
        auth=AuthDeps(db=app_engine, jwt_secret="models-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def role_api(role_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    async with _session(role_app) as signed_in:
        yield signed_in


_SIGV4 = {"aws_access_key_id": "AKIATEST", "aws_secret_access_key": "shhh-secret"}


async def _role_connection(
    client: httpx.AsyncClient, name: str = "AWS prod", region: str = "eu-west-1"
) -> dict[str, Any]:
    response = await client.post(
        "/api/credentials",
        json={"name": name, "type": "aws_role", "data": {"role_arn": _ROLE_ARN, "region": region}},
        headers=CSRF,
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def _credential_row(admin_engine: AsyncEngine, credential_id: str) -> Any:
    async with admin_engine.begin() as conn:
        return (
            await conn.execute(
                text("SELECT id, type, data_enc FROM credentials WHERE id = :id"),
                {"id": credential_id},
            )
        ).first()


async def test_a_bedrock_model_points_at_an_aws_role_connection(
    role_api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    client, workspace_id = role_api
    connection = await _role_connection(client)
    profile = await _create(
        client,
        "bedrock-role",
        provider="bedrock",
        model="us.anthropic.claude-haiku-4-5",
        connection_id=connection["id"],
    )
    assert profile["has_credential"] is True
    assert profile["credential"] == {"id": connection["id"], "name": "AWS prod", "type": "aws_role"}

    # The resolver hands the model layer a role reference, never keys, and the
    # connection's region only because the model names none of its own.
    resolver = PostgresModelResolver(app_engine, crypto)
    resolved = await resolver.resolve_profile(workspace_id, "bedrock-role")
    assert resolved is not None
    assert resolved["api_key"] is None
    assert resolved["credential_params"] == {}
    assert resolved["params"] == {"aws_region_name": "eu-west-1"}
    role = resolved["aws_role"]
    assert role["connection_id"] == connection["id"]
    assert role["role_arn"] == _ROLE_ARN
    assert role["external_id"].startswith("tamtree-")

    await client.put(
        f"/api/models/{profile['id']}",
        json={"params": {"aws_region_name": "us-west-2"}},
        headers=CSRF,
    )
    resolved = await resolver.resolve_profile(workspace_id, "bedrock-role")
    assert resolved is not None
    assert resolved["params"] == {"aws_region_name": "us-west-2"}  # the model's own wins


async def test_a_connection_is_checked_before_a_model_points_at_it(
    role_api: tuple[httpx.AsyncClient, str], role_app: FastAPI
) -> None:
    client, _ = role_api
    connection = await _role_connection(client)
    bedrock = {"provider": "bedrock", "model": "us.anthropic.claude-haiku-4-5"}

    async def refused(**payload: Any) -> str:
        response = await client.post(
            "/api/models", json={"name": f"m-{uuid.uuid4().hex[:6]}", **payload}, headers=CSRF
        )
        assert response.status_code == 422, response.text
        return response.text

    assert "Only a Bedrock model" in await refused(
        provider="openai", model="gpt-test", connection_id=connection["id"]
    )
    keys = await client.post(
        "/api/credentials",
        json={"name": "not a role", "type": "api_key", "data": {"api_key": "sk-x"}},
        headers=CSRF,
    )
    assert "AWS role connection" in await refused(**bedrock, connection_id=keys.json()["id"])
    assert "does not exist" in await refused(**bedrock, connection_id=str(uuid.uuid4()))
    assert "invalid connection_id" in await refused(**bedrock, connection_id="nope")
    assert "only one of" in await refused(
        **bedrock, connection_id=connection["id"], aws_credential=_SIGV4
    )

    # Another workspace's connection is not this workspace's to use.
    async with _session(role_app) as (other, _):
        theirs = await _role_connection(other, "Their AWS")
    assert "does not exist" in await refused(**bedrock, connection_id=theirs["id"])


async def test_a_model_never_deletes_or_overwrites_a_connection(
    role_api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, _ = role_api
    connection = await _role_connection(client)
    before = await _credential_row(admin_engine, connection["id"])
    profile = await _create(
        client,
        "bedrock-shared",
        provider="bedrock",
        model="us.anthropic.claude-haiku-4-5",
        connection_id=connection["id"],
    )

    # Role → keys: the keys go in a new row of the model's own.
    switched = await client.put(
        f"/api/models/{profile['id']}", json={"aws_credential": _SIGV4}, headers=CSRF
    )
    assert switched.status_code == 200, switched.text
    own = switched.json()["credential"]
    assert own["type"] == "aws_sigv4" and own["id"] != connection["id"]
    after = await _credential_row(admin_engine, connection["id"])
    assert (after.type, after.data_enc) == (before.type, before.data_enc)

    # Keys → role: the model's own key row goes, the connection is pointed at.
    back = await client.put(
        f"/api/models/{profile['id']}", json={"connection_id": connection["id"]}, headers=CSRF
    )
    assert back.status_code == 200, back.text
    assert back.json()["credential"]["id"] == connection["id"]
    assert await _credential_row(admin_engine, own["id"]) is None

    # A role-backed model cannot become another provider's.
    moved = await client.put(
        f"/api/models/{profile['id']}", json={"provider": "openai"}, headers=CSRF
    )
    assert moved.status_code == 422, moved.text

    # Deleting the model leaves the shared connection.
    deleted = await client.delete(f"/api/models/{profile['id']}", headers=CSRF)
    assert deleted.status_code == 204
    after = await _credential_row(admin_engine, connection["id"])
    assert (after.type, after.data_enc) == (before.type, before.data_enc)


async def test_a_deleted_connection_leaves_its_models_saying_so(
    role_api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    from tamtree_ai.providers.models import ModelProfile, missing_credential

    client, workspace_id = role_api
    connection = await _role_connection(client)
    profile = await _create(
        client,
        "bedrock-orphan",
        provider="bedrock",
        model="us.anthropic.claude-haiku-4-5",
        connection_id=connection["id"],
    )
    gone = await client.delete(f"/api/credentials/{connection['id']}", headers=CSRF)
    assert gone.status_code == 204, gone.text

    listed = (await client.get("/api/models", headers=CSRF)).json()["items"]
    [orphan] = [item for item in listed if item["id"] == profile["id"]]
    assert orphan["has_credential"] is False
    assert orphan["credential"] is None

    resolved = await PostgresModelResolver(app_engine, crypto).resolve_profile(
        workspace_id, "bedrock-orphan"
    )
    assert resolved is not None and resolved["aws_role"] is None
    reason = missing_credential(ModelProfile.model_validate(resolved))
    assert reason is not None and "connection was deleted" in reason
