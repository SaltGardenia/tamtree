"""P8.1 (D-K12) bring-your-own vector stores — connections, validation, linkage.

**The test that matters here is the negative one.** `test_a_novel_store_needs_no
_core_change` registers a fake adapter with a manifest core has never seen, then
creates a connection against it and binds a knowledge base to it. If that ever
requires editing `packages/*`, this phase has failed regardless of what else
passes — every `connectors/` sub-project is exactly this test done for real.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.credential_types import CredentialFieldSpec, CredentialTypeSpec
from tamtree_plugin_sdk.extension_manifest import ExtensionManifest
from tamtree_plugin_sdk.groups import GROUP_CREDENTIAL_TYPES, GROUP_VECTOR_STORES
from tamtree_plugin_sdk.manifest import CredentialRequirement, ParamField
from tamtree_plugin_sdk.vectorstore import (
    AdapterCapabilities,
    Chunk,
    ScoredChunk,
    VectorStoreAdapterBase,
)
from tamtree_server.app import create_app
from tamtree_server.auth import AuthDeps
from tamtree_server.v1 import V1Deps
from tamtree_testkit.vectorstore import api_memory_backing, install_memory_store

CSRF = {"X-Tamtree-Client": "studio"}


class _NovelStore(VectorStoreAdapterBase):
    """A store core has never heard of, declaring its own configuration.

    Deliberately not named after any real vendor: a test that used one would
    pass for the wrong reason the day someone added a special case for it.
    """

    name = "novel-store"
    capabilities = AdapterCapabilities(native_hybrid=False, native_keyword=False)
    manifest = ExtensionManifest(
        name="novel-store",
        display_name="Novel Store",
        description="A store that exists only in this test.",
        tier="code",
        group_label="Bring your own",
        params=[
            ParamField(name="endpoint", label="Endpoint", type="string", required=True),
            ParamField(name="shards", label="Shards", type="number", default=1),
            ParamField(name="secure", label="Secure", type="boolean", default=True),
        ],
        credentials=[CredentialRequirement(type="novel_api_key")],
    )

    def __init__(
        self, params: dict[str, Any] | None = None, credential: dict[str, str] | None = None
    ) -> None:
        self.params = params or {}
        self.credential = credential or {}
        self.upserted: list[Chunk] = []

    def for_connection(
        self, *, params: dict[str, Any], credential: dict[str, str]
    ) -> "_NovelStore":
        return _NovelStore(params, credential)

    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None:
        return None

    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Chunk]) -> None:
        self.upserted.extend(chunks)

    async def delete(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        document_id: str | None = None,
        chunk_ids: list[str] | None = None,
    ) -> None:
        return None

    async def dense_search(
        self, workspace_id: str, kb_id: str, *args: Any, **kwargs: Any
    ) -> list[ScoredChunk]:
        return []

    async def keyword_search(
        self, workspace_id: str, kb_id: str, *args: Any, **kwargs: Any
    ) -> list[ScoredChunk]:
        return []


class _UnconfigurableStore(VectorStoreAdapterBase):
    """A store with no per-connection shape — the built-in case."""

    name = "deployment-store"

    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None:
        return None

    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Chunk]) -> None:
        return None

    async def delete(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        document_id: str | None = None,
        chunk_ids: list[str] | None = None,
    ) -> None:
        return None

    async def dense_search(
        self, workspace_id: str, kb_id: str, *args: Any, **kwargs: Any
    ) -> list[ScoredChunk]:
        return []

    async def keyword_search(
        self, workspace_id: str, kb_id: str, *args: Any, **kwargs: Any
    ) -> list[ScoredChunk]:
        return []


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    registry.register(GROUP_VECTOR_STORES, "novel-store", _NovelStore(), plugin="tests")
    # An adapter that declares a credential *requirement* must also contribute
    # the credential **type** (D-G6), or the user cannot create the thing it
    # asks for. Worth knowing before writing a `connectors/` adapter: the two
    # halves live in different entry-point groups and nothing joins them up.
    registry.register(
        GROUP_CREDENTIAL_TYPES,
        "novel_api_key",
        CredentialTypeSpec(
            type="novel_api_key",
            display_name="Novel Store API key",
            description="Credential for the store that exists only in this test.",
            auth_kind="api_key",
            fields=[CredentialFieldSpec(name="api_key", label="API key", secret=True)],
        ),
        plugin="tests",
    )
    registry.register(
        GROUP_VECTOR_STORES, "deployment-store", _UnconfigurableStore(), plugin="tests"
    )
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p8-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=ws_app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    registered = await client.post(
        "/api/auth/register",
        json={
            "name": "BYOVS Tester",
            "email": f"byovs-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert registered.status_code == 201, registered.text
    yield client
    await client.aclose()


async def _credential(api: httpx.AsyncClient, admin: AsyncEngine) -> str:
    """A credential row for this client's workspace, written directly.

    Not through `/api/credentials`: that needs the envelope-encryption key this
    app fixture does not carry, and what this file is testing is the connection,
    not the §7 store. The row's *ciphertext* is never read here — the connection
    holds a reference, and decryption happens on the ingest path.
    """
    async with admin.begin() as conn:
        workspace_id = (
            await conn.execute(text("SELECT id FROM workspaces ORDER BY created_at DESC LIMIT 1"))
        ).scalar_one()
        credential_id = str(uuid.uuid4())
        await conn.execute(
            text(
                "INSERT INTO credentials (id, workspace_id, name, type, data_enc)"
                " VALUES (:id, :ws, 'Novel key', 'novel_api_key', :enc)"
            ),
            {"id": credential_id, "ws": workspace_id, "enc": b"ciphertext"},
        )
    return credential_id


async def _connection(
    api: httpx.AsyncClient, admin: AsyncEngine, **overrides: Any
) -> httpx.Response:
    body: dict[str, Any] = {
        "name": "Team store",
        "provider": "novel-store",
        "credential_id": await _credential(api, admin),
        "params": {"endpoint": "https://vectors.internal"},
    }
    body.update(overrides)
    return await api.post("/api/vector-store-connections", json=body, headers=CSRF)


# -- the phase's actual contract ----------------------------------------------


async def test_a_novel_store_needs_no_core_change(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The negative acceptance test (D-K12/BC5).

    A store core has never heard of, declaring its own params and its own
    credential type, is configurable and bindable end to end. Nothing in
    `packages/*` names it, and nothing had to change for it to work — which is
    what every `connectors/` sub-project depends on being true.
    """
    created = await _connection(api, admin_engine)
    assert created.status_code == 201, created.text
    connection = created.json()
    assert connection["provider"] == "novel-store"
    # Declared defaults are materialized, so the stored row is what the adapter
    # will actually be handed rather than a partial the adapter must re-guess.
    assert connection["params"] == {
        "endpoint": "https://vectors.internal",
        "shards": 1,
        "secure": True,
    }

    kb = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "Bring your own KB",
            "embed_profile": "fake",
            "vector_store": "novel-store",
            "vector_store_connection_id": connection["id"],
        },
        headers=CSRF,
    )
    assert kb.status_code == 201, kb.text
    assert kb.json()["vector_store_connection_id"] == connection["id"]


# -- validation ---------------------------------------------------------------


async def test_an_unregistered_provider_is_refused_with_what_is_registered(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """ "Unknown store" alone leaves a reader unable to tell a typo from a plugin
    they never installed."""
    resp = await _connection(api, admin_engine, provider="not-installed")
    assert resp.status_code == 422, resp.text
    assert "novel-store" in resp.text


async def test_a_store_configured_by_the_deployment_takes_no_connection(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The built-in case: a connection row pointing at it would be a setting
    with nowhere to apply."""
    resp = await _connection(api, admin_engine, provider="deployment-store", params={})
    assert resp.status_code == 422
    assert "cannot take" in resp.text


async def test_a_missing_required_param_is_refused_by_its_label(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    resp = await _connection(api, admin_engine, params={"shards": 2})
    assert resp.status_code == 422
    assert "Endpoint is required" in resp.text


def test_a_required_param_left_at_its_default_is_satisfied_by_it() -> None:
    """The form shows a default as already chosen and posts only the fields the
    user touched. OpenSearch's required `auth_mode` defaults to `basic`: the
    probe passed and the save then refused "Authentication is required"."""
    from tamtree_server.vector_store_connections import _validate_params

    fields = [
        ParamField(name="url", label="Endpoint", type="string", required=True),
        ParamField(
            name="auth_mode", label="Authentication", type="string", required=True, default="basic"
        ),
    ]
    assert _validate_params(fields, {"url": "https://x"}) == {
        "url": "https://x",
        "auth_mode": "basic",
    }


async def test_an_undeclared_param_is_refused_rather_than_dropped(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Storing a key the adapter never reads is how a connection ends up looking
    configured and behaving as though it is not."""
    resp = await _connection(api, admin_engine, params={"endpoint": "https://x", "apiKey": "oops"})
    assert resp.status_code == 422
    assert "apiKey" in resp.text
    assert "endpoint" in resp.text, "the refusal names what it does accept"


async def test_a_form_posted_number_is_coerced_not_refused(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A browser posts strings. `"4"` for a number field is the browser being a
    browser, not the user being wrong."""
    created = await _connection(api, admin_engine, params={"endpoint": "https://x", "shards": "4"})
    assert created.status_code == 201, created.text
    assert created.json()["params"]["shards"] == 4


async def test_an_uncoercible_value_is_refused_by_its_label(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    resp = await _connection(api, admin_engine, params={"endpoint": "https://x", "shards": "many"})
    assert resp.status_code == 422
    assert "Shards must be a number" in resp.text


async def test_a_required_credential_is_named_by_type(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Named by type because that is what the user then goes and creates."""
    resp = await _connection(api, admin_engine, credential_id=None)
    assert resp.status_code == 422
    assert "novel_api_key" in resp.text


# -- lifecycle ----------------------------------------------------------------


async def test_connections_are_listed_and_edited(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    created = (await _connection(api, admin_engine)).json()
    listed = await api.get("/api/vector-store-connections")
    assert [item["id"] for item in listed.json()["items"]] == [created["id"]]

    patched = await api.patch(
        f"/api/vector-store-connections/{created['id']}",
        json={"name": "Renamed", "params": {"endpoint": "https://other", "shards": 3}},
        headers=CSRF,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["name"] == "Renamed"
    assert patched.json()["params"]["endpoint"] == "https://other"


async def test_a_duplicate_name_is_a_conflict(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    assert (await _connection(api, admin_engine)).status_code == 201
    assert (await _connection(api, admin_engine)).status_code == 409


async def test_a_connection_in_use_cannot_be_deleted(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Silently repointing those knowledge bases at the built-in store would
    leave them searching an empty collection while reporting success."""
    connection = (await _connection(api, admin_engine)).json()
    await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "Attached KB",
            "embed_profile": "fake",
            "vector_store": "novel-store",
            "vector_store_connection_id": connection["id"],
        },
        headers=CSRF,
    )

    deleted = await api.delete(f"/api/vector-store-connections/{connection['id']}", headers=CSRF)
    assert deleted.status_code == 409
    assert "Attached KB" in deleted.text, "the refusal names what is using it"


async def test_an_unused_connection_deletes(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    connection = (await _connection(api, admin_engine)).json()
    assert (
        await api.delete(f"/api/vector-store-connections/{connection['id']}", headers=CSRF)
    ).status_code == 204
    assert (await api.get("/api/vector-store-connections")).json()["items"] == []


async def test_a_kb_cannot_point_at_another_workspaces_connection(
    api: httpx.AsyncClient, ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """RLS makes the row invisible rather than the reference invalid, so without
    this check the insert fails with a constraint error that reads like a bug.
    "Not found" is also the right answer for someone else's — the same rule
    every other cross-tenant lookup follows."""
    other = httpx.AsyncClient(transport=httpx.ASGITransport(app=ws_app), base_url="http://test")
    try:
        await other.post(
            "/api/auth/register",
            json={
                "name": "Other",
                "email": f"other-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        theirs = (await _connection(other, admin_engine)).json()
    finally:
        await other.aclose()

    resp = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "Sneaky KB",
            "embed_profile": "fake",
            "vector_store": "novel-store",
            "vector_store_connection_id": theirs["id"],
        },
        headers=CSRF,
    )
    assert resp.status_code == 422
    assert "not found" in resp.text


async def test_a_connection_is_invisible_across_workspaces(
    api: httpx.AsyncClient, ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """The tenant-isolation assertion for the new table, run through the app's
    own `tamtree_app` role rather than a superuser — against the owner it would
    prove nothing."""
    await _connection(api, admin_engine)
    other = httpx.AsyncClient(transport=httpx.ASGITransport(app=ws_app), base_url="http://test")
    try:
        await other.post(
            "/api/auth/register",
            json={
                "name": "Other",
                "email": f"other-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert (await other.get("/api/vector-store-connections")).json()["items"] == []
    finally:
        await other.aclose()


# -- resolution precedence ----------------------------------------------------


async def test_the_connection_wins_over_the_store_column(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Precedence is connection → `vector_store` → built-in, and a KB with no
    connection resolves exactly as it did before P8 (BC1)."""
    from tamtree_server.vector_store_connections import resolve_kb_adapter

    connection = (await _connection(api, admin_engine)).json()
    kb = (
        await api.post(
            "/api/knowledge-bases",
            json={
                **await api_memory_backing(api),
                "name": "Resolving KB",
                "embed_profile": "fake",
                # The column names another store; the connection is what should
                # win, and a resolver that read the column first would silently
                # write vectors to the wrong store.
                "backing": "vector_store",
                "vector_store": "memory",
                "vector_store_connection_id": connection["id"],
            },
            headers=CSRF,
        )
    ).json()

    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    registry.register(GROUP_VECTOR_STORES, "novel-store", _NovelStore(), plugin="tests")

    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT workspace_id, vector_store, vector_store_connection_id"
                    " FROM knowledge_bases WHERE id = :id"
                ),
                {"id": kb["id"]},
            )
        ).one()
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"),
            {"ws": str(row.workspace_id)},
        )
        adapter = await resolve_kb_adapter(
            conn,
            registry,
            workspace_id=str(row.workspace_id),
            vector_store=str(row.vector_store),
            connection_id=str(row.vector_store_connection_id),
        )

    assert isinstance(adapter, _NovelStore)
    # Bound to *this* connection's configuration, not the registry singleton's —
    # one process serves every workspace, so an adapter that reconfigured itself
    # in place would answer the wrong endpoint for whichever request lost.
    assert adapter.params["endpoint"] == "https://vectors.internal"


async def test_a_kb_with_no_connection_is_refused(app_engine: AsyncEngine) -> None:
    """ADR D1: no fallback to the `vector_store` column or an instance-wide
    store — a KB without a connection is unbound, and nothing is written."""
    from tamtree_server.vector_store_connections import resolve_kb_adapter
    from tamtree_server.vectorstores import UnknownVectorStoreError

    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    async with app_engine.begin() as conn:
        with pytest.raises(UnknownVectorStoreError):
            await resolve_kb_adapter(
                conn,
                registry,
                workspace_id=str(uuid.uuid4()),
                vector_store="memory",
                connection_id=None,
            )


# -- knowledge-plugins B5: connection health ----------------------------------


async def test_health_probes_the_store_and_caches_the_answer(api: httpx.AsyncClient) -> None:
    connection_id = (await api_memory_backing(api))["vector_store_connection_id"]
    first = await api.post(f"/api/vector-store-connections/{connection_id}/health", headers=CSRF)
    assert first.status_code == 200, first.text
    body = first.json()
    assert (body["ok"], body["breaker"], body["cached"]) == (True, "healthy", False)

    again = (
        await api.post(f"/api/vector-store-connections/{connection_id}/health", headers=CSRF)
    ).json()
    assert again["cached"] is True, "a page of rows must not become a probe storm"

    fresh = (
        await api.post(
            f"/api/vector-store-connections/{connection_id}/health?refresh=true", headers=CSRF
        )
    ).json()
    assert fresh["cached"] is False


async def test_health_says_so_when_a_store_offers_no_probe(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """`None`, not a guess: the store simply does not report its health."""
    connection = (await _connection(api, admin_engine)).json()
    body = (
        await api.post(f"/api/vector-store-connections/{connection['id']}/health", headers=CSRF)
    ).json()
    assert body["ok"] is None
    assert "does not report" in body["detail"]


async def test_health_of_an_unknown_connection_is_404(api: httpx.AsyncClient) -> None:
    resp = await api.post(f"/api/vector-store-connections/{uuid.uuid4()}/health", headers=CSRF)
    assert resp.status_code == 404


async def test_connection_rows_carry_the_breaker_state(api: httpx.AsyncClient) -> None:
    await api_memory_backing(api)
    rows = (await api.get("/api/vector-store-connections")).json()["items"]
    assert rows and all(row["health"] == "healthy" for row in rows)


async def test_kb_health_probes_whatever_backs_the_kb(api: httpx.AsyncClient) -> None:
    kb = (
        await api.post(
            "/api/knowledge-bases",
            json={**await api_memory_backing(api), "name": "Probed", "embed_profile": "fake"},
            headers=CSRF,
        )
    ).json()
    body = (await api.post(f"/api/knowledge-bases/{kb['id']}/health", headers=CSRF)).json()
    assert body["ok"] is True


# -- knowledge indexing 3.1: the egress guard -----------------------------------


async def test_a_connection_to_a_private_address_is_refused_at_save(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_EGRESS_BLOCK_PRIVATE", "true")
    refused = await _connection(
        api, admin_engine, name="Sneaky", params={"endpoint": "http://169.254.169.254"}
    )
    assert refused.status_code == 422, refused.text
    error = refused.json()["error"]
    assert error["code"] == "egress_blocked"
    assert "TAMTREE_VECTOR_STORE_PRIVATE_HOSTS" in error["message"]


async def test_an_operator_named_private_host_is_saved(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_EGRESS_BLOCK_PRIVATE", "true")
    monkeypatch.setenv("TAMTREE_VECTOR_STORE_PRIVATE_HOSTS", "localhost")
    saved = await _connection(
        api, admin_engine, name="Local store", params={"endpoint": "http://localhost:6333"}
    )
    assert saved.status_code == 201, saved.text


# -- knowledge indexing 3.4 / 3.6 ----------------------------------------------


async def _workspace(admin: AsyncEngine) -> str:
    async with admin.connect() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT id FROM workspaces ORDER BY created_at DESC LIMIT 1")
                )
            ).scalar_one()
        )


async def test_a_credential_that_does_not_exist_is_said_plainly(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """3.6: it used to read as "a connection with that name already exists"."""
    response = await _connection(api, admin_engine, credential_id=str(uuid.uuid4()))
    assert response.status_code == 422
    assert "does not exist in this workspace" in response.json()["error"]["message"]


async def test_a_credential_of_the_wrong_type_is_refused_by_type(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    credential = await _credential(api, admin_engine)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE credentials SET type = 'slack_api' WHERE id = :id"), {"id": credential}
        )
    response = await _connection(api, admin_engine, credential_id=credential)
    assert response.status_code == 422
    assert "novel_api_key credential, not slack_api" in response.json()["error"]["message"]


async def test_connections_say_who_uses_them(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """3.4: the knowledge bases on a connection, including one with only an
    index generation there (the old copy of a store move)."""
    connection = (await _connection(api, admin_engine)).json()
    other = (await _connection(api, admin_engine, name="Other store")).json()
    kb = (
        await api.post(
            "/api/knowledge-bases",
            json={
                **await api_memory_backing(api),
                "name": "Handbook",
                "embed_profile": "fake",
                "vector_store": "novel-store",
                "vector_store_connection_id": connection["id"],
            },
            headers=CSRF,
        )
    ).json()
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO kb_index_generations (workspace_id, kb_id, generation,"
                " connection_id, state) SELECT workspace_id, id, 1, :other, 'building'"
                " FROM knowledge_bases WHERE id = :kb"
            ),
            {"other": other["id"], "kb": kb["id"]},
        )

    rows = {
        row["id"]: row for row in (await api.get("/api/vector-store-connections")).json()["items"]
    }
    assert [user["name"] for user in rows[connection["id"]]["used_by"]] == ["Handbook"]
    assert [user["name"] for user in rows[other["id"]]["used_by"]] == ["Handbook"]
    refused = await api.delete(f"/api/vector-store-connections/{other['id']}", headers=CSRF)
    assert refused.status_code == 409
    assert "Handbook" in refused.text


async def test_pending_drops_are_listed_counted_and_can_be_forgotten(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    connection = (await _connection(api, admin_engine)).json()
    workspace = await _workspace(admin_engine)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO kb_store_tombstones (workspace_id, connection_id, vector_store,"
                " index_key, reason, last_error) VALUES (:ws, :c, 'novel-store', 'kb-g1',"
                " 'retired', 'ConnectionError')"
            ),
            {"ws": workspace, "c": connection["id"]},
        )
    rows = {
        row["id"]: row for row in (await api.get("/api/vector-store-connections")).json()["items"]
    }
    assert rows[connection["id"]]["pending_drops"] == 1

    (drop,) = (await api.get("/api/vector-store-connections/pending-drops")).json()["items"]
    assert (drop["connection_name"], drop["index_key"], drop["reason"]) == (
        "Team store",
        "kb-g1",
        "retired",
    )
    forgot = await api.delete(
        f"/api/vector-store-connections/pending-drops/{drop['id']}", headers=CSRF
    )
    assert forgot.status_code == 204
    assert (await api.get("/api/vector-store-connections/pending-drops")).json()["items"] == []


async def test_a_store_that_refuses_its_settings_is_a_422_with_its_reason(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """3.6: `for_connection` raising used to surface as a 500."""
    connection = (await _connection(api, admin_engine)).json()

    def refuse(self: Any, *, params: dict[str, Any], credential: dict[str, str]) -> Any:
        raise ValueError("shards must be a power of two")

    monkeypatch.setattr(_NovelStore, "for_connection", refuse)
    response = await api.post(
        f"/api/vector-store-connections/{connection['id']}/health", headers=CSRF
    )
    assert response.status_code == 422
    assert "shards must be a power of two" in response.json()["error"]["message"]


async def test_a_bound_adapter_is_reused_until_the_connection_changes(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, ws_app: FastAPI
) -> None:
    """3.6: binding decrypts the credential, so a search reuses a binding for
    a minute, and an edit binds afresh."""
    from tamtree_server.vector_store_resolution import resolve_kb_adapter

    connection = (await _connection(api, admin_engine)).json()
    workspace = await _workspace(admin_engine)
    registry = ws_app.state.v1.registry

    async def bind() -> Any:
        async with admin_engine.begin() as conn:
            return await resolve_kb_adapter(
                conn,
                registry,
                workspace_id=workspace,
                vector_store="novel-store",
                connection_id=connection["id"],
            )

    first, second = await bind(), await bind()
    assert first is second
    edited = await api.patch(
        f"/api/vector-store-connections/{connection['id']}",
        json={"params": {"endpoint": "https://vectors.internal", "shards": 2}},
        headers=CSRF,
    )
    assert edited.status_code == 200
    third = await bind()
    assert third is not first
    assert third.params["shards"] == 2


# -- 4.8: does an embedding model fit the store? -------------------------------


@pytest.mark.parametrize(
    ("dim", "limits", "metric", "ok", "says"),
    [
        (1536, (4096, ["cosine", "dot"]), "cosine", True, "Ready to index: 1536-d cosine into"),
        (3072, (2048, ["cosine"]), "cosine", False, "holds at most 2048"),
        (768, (4096, ["cosine"]), "l2", False, "doesn't support the l2 distance metric"),
        (None, (4096, ["cosine"]), "cosine", None, "No embedding model"),
    ],
)
async def test_the_fit_check_says_whether_vectors_fit_the_store(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    dim: int | None,
    limits: tuple[int, list[str]],
    metric: str,
    ok: bool | None,
    says: str,
) -> None:
    from tamtree_server import vector_store_connections as module

    async def width(*_: Any) -> tuple[int | None, str]:
        return dim, "" if dim else "No embedding model is set up yet."

    async def store(*_: Any) -> tuple[int | None, list[str], str]:
        return limits[0], limits[1], ""

    monkeypatch.setattr(module, "embedding_width", width)
    monkeypatch.setattr(module, "_store_limits", store)
    created = await _connection(api, admin_engine)
    assert created.status_code == 201, created.text

    response = await api.post(
        f"/api/vector-store-connections/{created.json()['id']}/fit",
        json={"embed_profile": "", "distance_metric": metric},
        headers=CSRF,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is ok
    assert says in body["message"]
    assert body["connection_name"] == "Team store"


async def test_the_fit_check_on_an_unknown_connection_is_a_404(api: httpx.AsyncClient) -> None:
    response = await api.post(
        f"/api/vector-store-connections/{uuid.uuid4()}/fit", json={}, headers=CSRF
    )
    assert response.status_code == 404


async def test_the_inventory_says_which_stores_each_connection_configures(
    api: httpx.AsyncClient,
) -> None:
    """Phase 7: a store with no `for_connection` is the deployment's one store;
    the inventory says so, and whether a store can attach a collection."""
    listed = await api.get("/api/extensions?family=vector_stores", headers=CSRF)
    assert listed.status_code == 200, listed.text
    by_name = {item["name"]: item["capabilities"] for item in listed.json()["items"]}
    assert by_name["novel-store"]["per_connection"] is True
    assert by_name["deployment-store"]["per_connection"] is False
    assert by_name["memory"]["attach"] is True
    assert by_name["novel-store"]["attach"] is False
