"""Managed memory.read / memory.write native tools: write-then-read
round-trip through the CompositeToolRuntime native path against the real
pgvector store, input validation, best-effort embedding degradation, and —
through the tools themselves — workspace isolation (the RLS mechanics are
proven in test_pgvector_memory.py)."""

import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_ai.tools.runtime import CompositeToolRuntime
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.tools import ToolLimits, ToolResult, ToolSpec
from tamtree_server.agents.memory_tools import (
    ENTRYPOINT_READ,
    ENTRYPOINT_WRITE,
    MemoryReadRuntime,
    MemoryWriteRuntime,
)
from tamtree_server.agents.pgvector_memory import configure as configure_memory

_FAKE_PROFILE: dict[str, Any] = {
    "id": "11111111-1111-1111-1111-111111111111",
    "name": "fake",
    "provider": "fake",
    "model": "fakemodel",
    "params": {},
    "api_key": None,
    "is_default": True,
}


class FakeModels:
    async def resolve_profile(
        self, workspace_id: str, name: str | None = None
    ) -> dict[str, Any] | None:
        return _FAKE_PROFILE

    async def resolve_builtin(self, workspace_id: str, builtin: str) -> dict[str, Any] | None:
        return await self.resolve_profile(workspace_id, None)

    async def resolve_route(
        self,
        workspace_id: str,
        *,
        tier: str | None = None,
        profile_name: str | None = None,
    ) -> list[dict[str, Any]]:
        profile = await self.resolve_profile(workspace_id, profile_name)
        return [profile] if profile is not None else []

    async def test_connection(self, workspace_id: str, profile_id: str) -> dict[str, Any]:
        return {"ok": True, "message": "connected", "latency_ms": 0}

    async def resolve_pricing(self, provider: str, model: str) -> dict[str, Any] | None:
        return None


class NoProfileModels(FakeModels):
    """A workspace with no default model profile — embedding degrades."""

    async def resolve_profile(
        self, workspace_id: str, name: str | None = None
    ) -> dict[str, Any] | None:
        return None


@pytest.fixture
def registry(engine_role_engine: AsyncEngine) -> PluginRegistry:
    configure_memory(engine=engine_role_engine)
    reg = PluginRegistry()
    reg.discover()
    return reg


async def _seed_workspace(admin: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
    return ws


def _runtime(
    engine_role: AsyncEngine, registry: PluginRegistry, models: FakeModels | None = None
) -> CompositeToolRuntime:
    models = models or FakeModels()
    return CompositeToolRuntime(
        native_runtimes={
            ENTRYPOINT_READ: MemoryReadRuntime(
                engine=engine_role, registry=registry, models=models
            ),
            ENTRYPOINT_WRITE: MemoryWriteRuntime(
                engine=engine_role, registry=registry, models=models
            ),
        }
    )


_READ = ToolSpec(id="mem-read", kind="native", entrypoint=ENTRYPOINT_READ)
_WRITE = ToolSpec(id="mem-write", kind="native", entrypoint=ENTRYPOINT_WRITE)
_LIMITS = ToolLimits()


async def _call(
    runtime: CompositeToolRuntime, spec: ToolSpec, input: dict[str, Any], ws: str
) -> ToolResult:
    return await runtime.execute(spec, input, workspace_id=ws, idempotency_key=None, limits=_LIMITS)


async def test_write_then_read_round_trip(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    eu = str(uuid.uuid4())
    runtime = _runtime(engine_role_engine, registry)

    written = await _call(
        runtime,
        _WRITE,
        {"scope_key": eu, "text": "Prefers email over phone.", "metadata": {"source": "test"}},
        ws,
    )
    assert written.ok, written.error
    assert written.output is not None
    assert written.output["ok"] is True
    memory_id = written.output["id"]
    assert memory_id

    read = await _call(runtime, _READ, {"scope_key": eu, "query": "contact preference"}, ws)
    assert read.ok, read.error
    assert read.output is not None
    memories = read.output["memories"]
    assert [m["text"] for m in memories] == ["Prefers email over phone."]
    assert memories[0]["id"] == memory_id  # the minted id reads back
    assert memories[0]["scope"] == "user"  # the default scope
    assert memories[0]["scope_key"] == eu
    assert memories[0]["metadata"] == {"source": "test", "embed_profile": "fake"}


async def test_bad_scope_rejected(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    runtime = _runtime(engine_role_engine, registry)
    bad_write = await _call(runtime, _WRITE, {"scope": "galaxy", "scope_key": "x", "text": "t"}, ws)
    assert not bad_write.ok
    assert bad_write.error is not None and "scope" in bad_write.error
    bad_read = await _call(runtime, _READ, {"scope": "galaxy", "scope_key": "x", "query": "q"}, ws)
    assert not bad_read.ok
    assert bad_read.error is not None and "scope" in bad_read.error


async def test_missing_required_fields_fail(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    runtime = _runtime(engine_role_engine, registry)
    for spec, input in (
        (_READ, {"query": "no scope_key"}),
        (_READ, {"scope_key": "eu-1"}),  # no query
        (_WRITE, {"text": "no scope_key"}),
        (_WRITE, {"scope_key": "eu-1"}),  # no text
    ):
        result = await _call(runtime, spec, input, ws)
        assert not result.ok, (spec.id, input)
        assert result.error is not None


async def test_read_unknown_scope_key_is_empty(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    runtime = _runtime(engine_role_engine, registry)
    read = await _call(runtime, _READ, {"scope_key": str(uuid.uuid4()), "query": "anything"}, ws)
    assert read.ok, read.error
    assert read.output is not None and read.output["memories"] == []


async def test_workspace_isolation_through_tools(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Written through the tool in workspace A, invisible to a read in
    workspace B even with A's exact scope_key (FORCE RLS underneath)."""
    ws_a = await _seed_workspace(admin_engine)
    ws_b = await _seed_workspace(admin_engine)
    eu = str(uuid.uuid4())
    runtime = _runtime(engine_role_engine, registry)

    written = await _call(runtime, _WRITE, {"scope_key": eu, "text": "secret A memory"}, ws_a)
    assert written.ok, written.error

    leaked = await _call(runtime, _READ, {"scope_key": eu, "query": "secret A memory"}, ws_b)
    assert leaked.ok, leaked.error
    assert leaked.output is not None and leaked.output["memories"] == []
    # A still reads its own.
    own = await _call(runtime, _READ, {"scope_key": eu, "query": "secret A memory"}, ws_a)
    assert own.ok and own.output is not None
    assert [m["text"] for m in own.output["memories"]] == ["secret A memory"]


async def test_write_degrades_to_text_only_without_profile(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """No workspace default profile: the write still lands (text-only, so it
    stays inspectable) and a read stays ok with no results (best-effort)."""
    ws = await _seed_workspace(admin_engine)
    eu = str(uuid.uuid4())
    runtime = _runtime(engine_role_engine, registry, models=NoProfileModels())

    written = await _call(runtime, _WRITE, {"scope_key": eu, "text": "text-only fact"}, ws)
    assert written.ok, written.error
    assert written.output is not None and written.output["id"]

    read = await _call(runtime, _READ, {"scope_key": eu, "query": "text-only fact"}, ws)
    assert read.ok, read.error
    assert read.output is not None and read.output["memories"] == []

    # The row exists text-only (embedding NULL, blank embed_profile).
    async with engine_role_engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws})
        row = (
            await conn.execute(
                text(
                    "SELECT text, embedding, embed_profile FROM agent_memories"
                    " WHERE scope_key = :key"
                ),
                {"key": eu},
            )
        ).one()
    assert row.text == "text-only fact"
    assert row.embedding is None
    assert row.embed_profile == ""


async def test_unregistered_store_is_a_tool_failure(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """An empty registry (no memory store) fails the tool call — never a
    crash (UnknownMemoryStoreError is caught at the tool boundary)."""
    ws = await _seed_workspace(admin_engine)
    runtime = _runtime(engine_role_engine, PluginRegistry())
    result = await _call(runtime, _READ, {"scope_key": "eu-1", "query": "q"}, ws)
    assert not result.ok
    assert result.error is not None and "unknown memory store" in result.error
