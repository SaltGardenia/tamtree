"""`web_search` — the workspace setup, the save-time refusal, and the runtime.

Holding a credential whose type a registered search provider reads *is* the
setup; there is no separate setting.
"""

import uuid
from collections.abc import AsyncIterator, Mapping
from typing import Any, ClassVar

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_ai.providers.search import TavilySearchProvider
from tamtree_ai.tools.builtin import BuiltinToolEntry, builtin_tool_specs
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.groups import GROUP_SEARCH_PROVIDERS
from tamtree_plugin_sdk.http_client import SafeHttpClient
from tamtree_plugin_sdk.search import SearchProviderError, SearchResult
from tamtree_plugin_sdk.tools import ToolLimits
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.tools.builtin import WebSearchRuntime
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


def _app(app_engine: AsyncEngine, registry: PluginRegistry) -> FastAPI:
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="web-search-test-secret-0123456789"),
    )


async def _client(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Search Tester",
            "email": f"ws-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client, str(register.json()["workspace_id"])


def _tavily_registry() -> PluginRegistry:
    registry = PluginRegistry()
    registry.register(GROUP_SEARCH_PROVIDERS, "tavily", TavilySearchProvider(), plugin="test")
    return registry


async def _seed_credential(admin_engine: AsyncEngine, workspace_id: str, kind: str) -> str:
    credential_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO credentials (id, workspace_id, name, type, data_enc)"
                " VALUES (:id, :ws, :name, :type, '\\x00')"
            ),
            {"id": credential_id, "ws": workspace_id, "name": f"{kind} key", "type": kind},
        )
    return credential_id


@pytest.fixture
async def tavily_api(app_engine: AsyncEngine) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    client, workspace_id = await _client(_app(app_engine, _tavily_registry()))
    yield client, workspace_id
    await client.aclose()


async def test_web_search_is_unavailable_and_refused_until_a_key_exists(
    tavily_api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = tavily_api
    status = {row["id"]: row for row in (await client.get("/api/agents/builtin-tools")).json()}
    assert status["web_fetch"] == {"id": "web_fetch", "available": True, "hint": None}
    assert status["web_search"]["available"] is False
    assert (
        status["web_search"]["hint"] == "Set up web search: add a Tavily API key under Credentials."
    )

    refused = await client.post(
        "/api/agents",
        json={"name": "Researcher", "builtin_tools": [{"id": "web_search"}]},
        headers=CSRF,
    )
    assert refused.status_code == 422, refused.text
    assert "Tavily API key" in refused.text

    # An unrelated credential type does not count.
    await _seed_credential(admin_engine, workspace_id, "bearer")
    assert (
        await client.post(
            "/api/agents",
            json={"name": "Researcher", "builtin_tools": [{"id": "web_search"}]},
            headers=CSRF,
        )
    ).status_code == 422

    await _seed_credential(admin_engine, workspace_id, "tavily")
    status = {row["id"]: row for row in (await client.get("/api/agents/builtin-tools")).json()}
    assert status["web_search"] == {"id": "web_search", "available": True, "hint": None}
    created = await client.post(
        "/api/agents",
        json={"name": "Researcher", "builtin_tools": [{"id": "web_search"}]},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text


async def test_an_agent_that_has_web_search_stays_saveable_after_the_key_goes(
    tavily_api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = tavily_api
    credential = await _seed_credential(admin_engine, workspace_id, "tavily")
    agent = (
        await client.post(
            "/api/agents",
            json={"name": "Researcher", "builtin_tools": [{"id": "web_search"}]},
            headers=CSRF,
        )
    ).json()
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM credentials WHERE id = :id"), {"id": credential})

    # The form re-sends what it has: not newly switched on, so not refused.
    patched = await client.patch(
        f"/api/agents/{agent['id']}",
        json={"instructions": "Search carefully.", "builtin_tools": [{"id": "web_search"}]},
        headers=CSRF,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["builtin_tools"] == [{"id": "web_search", "allow_autonomous": False}]


async def test_a_kernel_only_boot_has_no_web_search(app_engine: AsyncEngine) -> None:
    client, _ = await _client(_app(app_engine, PluginRegistry()))
    try:
        response = await client.get("/api/agents/builtin-tools")
        assert response.status_code == 200, response.text
        rows = response.json()
        search = next(row for row in rows if row["id"] == "web_search")
        assert search["available"] is False
        assert search["hint"] == "Web search isn't available on this Tamtree."
    finally:
        await client.aclose()


# -- the runtime -------------------------------------------------------------------


class _FakeProvider:
    name: ClassVar[str] = "fake"
    display_name: ClassVar[str] = "Fake"
    credential_type: ClassVar[str] = "tavily"

    def __init__(self, error: str | None = None) -> None:
        self.calls: list[tuple[str, int, dict[str, str]]] = []
        self._error = error

    async def search(
        self, query: str, k: int, *, credential: Mapping[str, str], http: SafeHttpClient
    ) -> list[SearchResult]:
        self.calls.append((query, k, dict(credential)))
        if self._error:
            raise SearchProviderError(self._error)
        return [
            SearchResult(title=f"Result {n}", url=f"https://example.com/{n}", snippet="…")
            for n in range(k)
        ]


class _FakeCredentials:
    async def get(
        self, workspace_id: str, credential_id: str, *, run_id: str | None = None
    ) -> dict[str, str]:
        return {"api_key": f"key-for-{credential_id}"}


class _Registry:
    """The two registry reads the runtime makes."""

    def __init__(self, provider: Any) -> None:
        self._provider = provider

    def search_providers(self) -> dict[str, Any]:
        return {self._provider.name: self._provider}

    def credential_providers(self) -> dict[str, Any]:
        return {"envelope": _FakeCredentials()}


async def _workspace(admin_engine: AsyncEngine) -> str:
    workspace_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'search', :slug)"),
            {"id": workspace_id, "slug": f"search-{workspace_id[:8]}"},
        )
    return workspace_id


async def _search(runtime: WebSearchRuntime, workspace_id: str, **input: Any) -> Any:
    [spec] = builtin_tool_specs([BuiltinToolEntry(id="web_search")])
    return await runtime.execute(
        spec, input, workspace_id=workspace_id, idempotency_key=None, limits=ToolLimits()
    )


async def test_runtime_uses_the_newest_key_and_caps_k(admin_engine: AsyncEngine) -> None:
    workspace_id = await _workspace(admin_engine)
    await _seed_credential(admin_engine, workspace_id, "tavily")
    newest = await _seed_credential(admin_engine, workspace_id, "tavily")
    provider = _FakeProvider()
    runtime = WebSearchRuntime(engine=admin_engine, registry=_Registry(provider))  # type: ignore[arg-type]

    result = await _search(runtime, workspace_id, query="tamtree launch", k=50)
    assert result.ok, result.error
    assert provider.calls == [("tamtree launch", 20, {"api_key": f"key-for-{newest}"})]
    assert result.output["provider"] == "fake"
    assert len(result.output["results"]) == 20

    default = await _search(runtime, workspace_id, query="again")
    assert len(default.output["results"]) == 5


async def test_runtime_without_a_key_says_how_to_set_it_up(admin_engine: AsyncEngine) -> None:
    workspace_id = await _workspace(admin_engine)
    runtime = WebSearchRuntime(engine=admin_engine, registry=_Registry(_FakeProvider()))  # type: ignore[arg-type]
    result = await _search(runtime, workspace_id, query="anything")
    assert not result.ok
    assert result.error == "Set up web search: add a Fake API key under Credentials."


async def test_runtime_reports_a_provider_failure(admin_engine: AsyncEngine) -> None:
    workspace_id = await _workspace(admin_engine)
    await _seed_credential(admin_engine, workspace_id, "tavily")
    runtime = WebSearchRuntime(
        engine=admin_engine,
        registry=_Registry(_FakeProvider(error="Tavily rejected the API key.")),  # type: ignore[arg-type]
    )
    result = await _search(runtime, workspace_id, query="anything")
    assert not result.ok
    assert result.error == "Web search failed: Tavily rejected the API key."


async def test_runtime_says_whether_it_can_run(admin_engine: AsyncEngine) -> None:
    """Crew segment resilience: what the harness asks before binding it."""
    workspace_id = await _workspace(admin_engine)
    runtime = WebSearchRuntime(engine=admin_engine, registry=_Registry(_FakeProvider()))  # type: ignore[arg-type]
    assert await runtime.unavailable(workspace_id) == (
        "Set up web search: add a Fake API key under Credentials."
    )
    await _seed_credential(admin_engine, workspace_id, "tavily")
    assert await runtime.unavailable(workspace_id) is None
