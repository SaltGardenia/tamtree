"""Declarative nodes: storage, isolation, precedence, and execution.

Cross-workspace assertions run on `app_engine` (`tamtree_app`, NOBYPASSRLS),
never the dev superuser: on a `rolbypassrls` connection RLS is not enforcing, so
an isolation test there proves nothing. Same rule the tests established, and
the same reason — this table now carries a second family's tenant data.
"""

import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk import ExecutionContext, Item, NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_server.plugins.declarative import (
    DeclarativeExtensionClash,
    PostgresDeclarativeNodeGate,
    declarative_node_specs,
    resolve_node_manifests,
    upsert_declarative_extension,
    warn_on_shadowed_declarative_extensions,
)

SPEC: dict[str, Any] = {
    "kind": "custom.acme-tickets",
    "display_name": "Acme Tickets",
    "params": [{"name": "project", "label": "Project", "type": "string", "required": True}],
    "credentials": [{"type": "api_key"}],
    "operation": {
        "url": "https://api.acme.example/v2/projects/{param.project}/tickets",
        "auth": {"kind": "bearer", "credential_field": "api_key"},
        "response": {"record_path": "data.items"},
    },
}

PER_ITEM_SPEC: dict[str, Any] = {
    "kind": "custom.acme-enrich",
    "display_name": "Acme Enrich",
    "operation": {
        "url": "https://api.acme.example/v2/tickets/{item.id}",
        "per_item": True,
    },
}


async def _workspace(engine: AsyncEngine, label: str) -> str:
    workspace_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :name, :slug)"),
            {"id": workspace_id, "name": label, "slug": f"{label}-{uuid.uuid4().hex[:10]}"},
        )
    return workspace_id


async def _install(
    engine: AsyncEngine,
    workspace_id: str,
    spec: dict[str, Any] | None = None,
    *,
    registry: PluginRegistry | None = None,
) -> str:
    payload = spec or SPEC
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        return await upsert_declarative_extension(
            conn,
            workspace_id=workspace_id,
            family=GROUP_NODES,
            name=payload["kind"],
            spec=payload,
            registry=registry,
        )


class _StubHttp:
    def __init__(self, *responses: httpx.Response) -> None:
        self._responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self.requests.append({"method": method, "url": url, **kwargs})
        return self._responses.pop(0) if self._responses else httpx.Response(200, json=[])

    async def aclose(self) -> None:
        return None


class _ShippedNode:
    manifest = NodeManifest.model_validate(
        {
            "name": "custom.acme-tickets",
            "display_name": "Acme Tickets (code)",
            "description": "the installed one",
            "category": "test",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main"}],
            "params": [],
        }
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": [Item.model_validate({"json": {"from": "code"}})]}


def _registry_with_code_node() -> PluginRegistry:
    registry = PluginRegistry()
    node = _ShippedNode()
    registry.register(GROUP_NODES, node.manifest.name, node, plugin="acme-plugin")
    return registry


# -- storage + tenant isolation -------------------------------------------------


@pytest.mark.asyncio
async def test_an_installed_node_is_readable_in_its_workspace(app_engine: AsyncEngine) -> None:
    workspace_id = await _workspace(app_engine, "nodeown")
    await _install(app_engine, workspace_id)

    specs = await declarative_node_specs(app_engine, workspace_id)
    assert specs["custom.acme-tickets"].display_name == "Acme Tickets"


@pytest.mark.asyncio
async def test_a_node_does_not_leak_across_workspaces(app_engine: AsyncEngine) -> None:
    """BC-D: the node family joins the tenant-leakage surface `Node` created."""
    owner = await _workspace(app_engine, "nodeowner")
    intruder = await _workspace(app_engine, "nodeintruder")
    await _install(app_engine, owner)

    assert await declarative_node_specs(app_engine, intruder) == {}
    catalog = await resolve_node_manifests(
        PluginRegistry(), workspace_id=intruder, engine=app_engine
    )
    assert "custom.acme-tickets" not in catalog


@pytest.mark.asyncio
async def test_a_row_that_no_longer_validates_is_omitted_not_fatal(
    app_engine: AsyncEngine,
) -> None:
    """One bad row must not take the whole palette — or a whole flow — down."""
    workspace_id = await _workspace(app_engine, "nodebad")
    await _install(app_engine, workspace_id)
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO declarative_extensions (id, workspace_id, family, name, spec, version)"
                " VALUES (:id, :ws, :family, :name, CAST(:spec AS jsonb), 1)"
            ),
            {
                "id": str(uuid.uuid4()),
                "ws": workspace_id,
                "family": GROUP_NODES,
                "name": "custom.broken",
                "spec": '{"kind": "custom.broken"}',  # no display_name, no operation
            },
        )

    catalog = await resolve_node_manifests(
        PluginRegistry(), workspace_id=workspace_id, engine=app_engine
    )
    assert "custom.acme-tickets" in catalog
    assert "custom.broken" not in catalog


# -- precedence ----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_node_may_not_shadow_an_installed_plugin(app_engine: AsyncEngine) -> None:
    workspace_id = await _workspace(app_engine, "nodeclash")
    with pytest.raises(DeclarativeExtensionClash, match="acme-plugin"):
        await _install(app_engine, workspace_id, registry=_registry_with_code_node())


@pytest.mark.asyncio
async def test_code_wins_the_catalog_and_the_clash_is_surfaced(app_engine: AsyncEngine) -> None:
    """A plugin installed *after* the row cannot be refused on write, so the
    precedence is applied and separately warned about — never silent."""
    workspace_id = await _workspace(app_engine, "nodeshadow")
    await _install(app_engine, workspace_id)
    registry = _registry_with_code_node()

    catalog = await resolve_node_manifests(registry, workspace_id=workspace_id, engine=app_engine)
    assert catalog["custom.acme-tickets"].display_name == "Acme Tickets (code)"
    assert catalog["custom.acme-tickets"].tier == "code"

    shadowed = await warn_on_shadowed_declarative_extensions(app_engine, registry, workspace_id)
    assert "custom.acme-tickets" in shadowed


@pytest.mark.asyncio
async def test_a_shadowed_row_is_not_offered_to_the_engine(app_engine: AsyncEngine) -> None:
    """The overlay cannot win a clash even if a future caller merged it the
    other way round — the shadowed row simply is not in it."""
    workspace_id = await _workspace(app_engine, "nodegateshadow")
    await _install(app_engine, workspace_id)
    gate = PostgresDeclarativeNodeGate(app_engine, registry=_registry_with_code_node())

    assert await gate.node_manifests(workspace_id) == {}


@pytest.mark.asyncio
async def test_the_gate_reparses_only_when_the_nodes_changed(
    app_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every step asks for the manifests. An unchanged catalog is served from
    the gate's copy; an install or an edit is seen by the very next call."""
    import tamtree_server.plugins.declarative as module

    workspace_id = await _workspace(app_engine, "nodegatecache")
    gate = PostgresDeclarativeNodeGate(app_engine, registry=PluginRegistry())
    assert await gate.node_manifests(workspace_id) == {}

    parses = 0
    real = module.declarative_node_specs

    async def counting(*args: Any, **kwargs: Any) -> Any:
        nonlocal parses
        parses += 1
        return await real(*args, **kwargs)

    monkeypatch.setattr(module, "declarative_node_specs", counting)
    await _install(app_engine, workspace_id)
    first = await gate.node_manifests(workspace_id)
    assert first["custom.acme-tickets"]["display_name"] == "Acme Tickets"
    assert await gate.node_manifests(workspace_id) == first
    assert parses == 1

    await _install(
        app_engine, workspace_id, {**SPEC, "display_name": "Acme Tickets v2", "version": 2}
    )
    edited = await gate.node_manifests(workspace_id)
    assert edited["custom.acme-tickets"]["display_name"] == "Acme Tickets v2"
    assert parses == 2


# -- the gate's execution -------------------------------------------------------


@pytest.mark.asyncio
async def test_the_gate_runs_the_operation_and_shapes_the_records(
    app_engine: AsyncEngine,
) -> None:
    workspace_id = await _workspace(app_engine, "nodeexec")
    await _install(app_engine, workspace_id)
    gate = PostgresDeclarativeNodeGate(app_engine, registry=PluginRegistry())
    http = _StubHttp(httpx.Response(200, json={"data": {"items": [{"id": "t-1"}, {"id": "t-2"}]}}))

    records = await gate.run_node_operation(
        workspace_id,
        "custom.acme-tickets",
        params={"project": "atlas"},
        credential={"api_key": "sekret"},
        items=[],
        http=http,  # type: ignore[arg-type]
    )

    assert records == [{"id": "t-1"}, {"id": "t-2"}]
    assert http.requests[0]["url"] == "https://api.acme.example/v2/projects/atlas/tickets"
    assert http.requests[0]["headers"]["Authorization"] == "Bearer sekret"


@pytest.mark.asyncio
async def test_per_item_fans_out_one_request_per_item(app_engine: AsyncEngine) -> None:
    """with the item reaching the URL through its own namespace."""
    workspace_id = await _workspace(app_engine, "nodefanout")
    await _install(app_engine, workspace_id, PER_ITEM_SPEC)
    gate = PostgresDeclarativeNodeGate(app_engine, registry=PluginRegistry())
    http = _StubHttp(
        httpx.Response(200, json=[{"n": 1}]),
        httpx.Response(200, json=[{"n": 2}]),
    )

    records = await gate.run_node_operation(
        workspace_id,
        "custom.acme-enrich",
        params={},
        credential=None,
        items=[{"id": "a"}, {"id": "b"}],
        http=http,  # type: ignore[arg-type]
    )

    assert records == [{"n": 1}, {"n": 2}]
    assert [request["url"] for request in http.requests] == [
        "https://api.acme.example/v2/tickets/a",
        "https://api.acme.example/v2/tickets/b",
    ]


@pytest.mark.asyncio
async def test_an_unresolved_item_field_fails_the_step(app_engine: AsyncEngine) -> None:
    """An unresolved placeholder is an error, never an empty string — the rule
    reaches the item namespace, so a mistyped field fails loudly."""
    from tamtree_nodes.declarative import DeclarativeOperationError

    workspace_id = await _workspace(app_engine, "nodeunresolved")
    await _install(app_engine, workspace_id, PER_ITEM_SPEC)
    gate = PostgresDeclarativeNodeGate(app_engine, registry=PluginRegistry())

    with pytest.raises(DeclarativeOperationError, match="has no value"):
        await gate.run_node_operation(
            workspace_id,
            "custom.acme-enrich",
            params={},
            credential=None,
            items=[{"ticket": "a"}],  # no `id`
            http=_StubHttp(),  # type: ignore[arg-type]
        )


@pytest.mark.asyncio
async def test_another_workspaces_node_is_not_runnable_by_name(app_engine: AsyncEngine) -> None:
    """Knowing the exact name buys nothing — the gate is workspace-scoped."""
    owner = await _workspace(app_engine, "noderunowner")
    intruder = await _workspace(app_engine, "noderunintruder")
    await _install(app_engine, owner)
    gate = PostgresDeclarativeNodeGate(app_engine, registry=PluginRegistry())

    with pytest.raises(KeyError, match=r"custom\.acme-tickets"):
        await gate.run_node_operation(
            intruder,
            "custom.acme-tickets",
            params={"project": "atlas"},
            credential=None,
            items=[],
            http=_StubHttp(),  # type: ignore[arg-type]
        )


# -- declarative triggers --------------------------------------------------

TRIGGER_SPEC: dict[str, Any] = {
    "kind": "custom.acme-new-tickets",
    "display_name": "New Acme ticket",
    "params": [{"name": "project", "label": "Project", "type": "string"}],
    "trigger": {
        "operation": {
            "url": "https://api.acme.example/v2/projects/{param.project}/tickets",
            "response": {"record_path": "data.items"},
        },
        "interval_s": 300,
        "dedupe_key": "id",
        "cursor": {
            "mode": "newest_seen",
            "record_field": "updated_at",
            "request_param": "since",
        },
    },
}


def _page(*records: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json={"data": {"items": list(records)}})


@pytest.mark.asyncio
async def test_a_trigger_poll_returns_records_and_a_watermark(app_engine: AsyncEngine) -> None:
    workspace_id = await _workspace(app_engine, "trigpoll")
    await _install(app_engine, workspace_id, TRIGGER_SPEC)
    gate = PostgresDeclarativeNodeGate(app_engine, registry=PluginRegistry())
    http = _StubHttp(
        _page({"id": "t-1", "updated_at": "2026-07-01"}, {"id": "t-2", "updated_at": "2026-07-03"})
    )

    records, watermark = await gate.run_trigger_poll(
        workspace_id,
        "custom.acme-new-tickets",
        params={"project": "atlas"},
        credential=None,
        watermark=None,
        http=http,  # type: ignore[arg-type]
    )

    assert [record["id"] for record in records] == ["t-1", "t-2"]
    assert watermark == "2026-07-03"
    assert http.requests[0]["url"] == "https://api.acme.example/v2/projects/atlas/tickets"
    # No watermark yet, so nothing is sent — the first poll asks for everything
    # and baselines it (the fire path is what refuses to fire).
    assert "since" not in (http.requests[0].get("params") or {})


@pytest.mark.asyncio
async def test_the_watermark_is_sent_on_the_next_poll(app_engine: AsyncEngine) -> None:
    workspace_id = await _workspace(app_engine, "trigwatermark")
    await _install(app_engine, workspace_id, TRIGGER_SPEC)
    gate = PostgresDeclarativeNodeGate(app_engine, registry=PluginRegistry())
    http = _StubHttp(_page({"id": "t-3", "updated_at": "2026-07-05"}))

    _records, watermark = await gate.run_trigger_poll(
        workspace_id,
        "custom.acme-new-tickets",
        params={"project": "atlas"},
        credential=None,
        watermark="2026-07-03",
        http=http,  # type: ignore[arg-type]
    )

    assert http.requests[0]["params"]["since"] == "2026-07-03"
    assert watermark == "2026-07-05"


@pytest.mark.asyncio
async def test_the_watermark_never_goes_backwards(app_engine: AsyncEngine) -> None:
    """A vendor that returns an older record than the watermark must not rewind
    it — the next poll would then re-ask for a window it already covered."""
    workspace_id = await _workspace(app_engine, "trigrewind")
    await _install(app_engine, workspace_id, TRIGGER_SPEC)
    gate = PostgresDeclarativeNodeGate(app_engine, registry=PluginRegistry())

    _records, watermark = await gate.run_trigger_poll(
        workspace_id,
        "custom.acme-new-tickets",
        params={"project": "atlas"},
        credential=None,
        watermark="2026-07-09",
        http=_StubHttp(_page({"id": "t-4", "updated_at": "2026-07-02"})),  # type: ignore[arg-type]
    )

    assert watermark == "2026-07-09"


@pytest.mark.asyncio
async def test_an_empty_poll_keeps_the_watermark(app_engine: AsyncEngine) -> None:
    workspace_id = await _workspace(app_engine, "trigempty")
    await _install(app_engine, workspace_id, TRIGGER_SPEC)
    gate = PostgresDeclarativeNodeGate(app_engine, registry=PluginRegistry())

    records, watermark = await gate.run_trigger_poll(
        workspace_id,
        "custom.acme-new-tickets",
        params={"project": "atlas"},
        credential=None,
        watermark="2026-07-03",
        http=_StubHttp(_page()),  # type: ignore[arg-type]
    )

    assert records == []
    assert watermark == "2026-07-03"


@pytest.mark.asyncio
async def test_a_watermark_containing_a_brace_is_sent_literally(
    app_engine: AsyncEngine,
) -> None:
    """The watermark is a vendor value the platform supplies to a *templated*
    field, so it is escaped as a literal — substitution, never concatenation."""
    workspace_id = await _workspace(app_engine, "trigbrace")
    await _install(app_engine, workspace_id, TRIGGER_SPEC)
    gate = PostgresDeclarativeNodeGate(app_engine, registry=PluginRegistry())
    http = _StubHttp(_page())

    await gate.run_trigger_poll(
        workspace_id,
        "custom.acme-new-tickets",
        params={"project": "atlas"},
        credential=None,
        watermark="{param.project}",
        http=http,  # type: ignore[arg-type]
    )

    assert http.requests[0]["params"]["since"] == "{param.project}"


@pytest.mark.asyncio
async def test_a_cursorless_trigger_reports_no_watermark(app_engine: AsyncEngine) -> None:
    """Dedupe-only is a complete answer; there is simply nothing to advance."""
    spec = {
        **TRIGGER_SPEC,
        "kind": "custom.acme-plain",
        "trigger": {
            "operation": {
                "url": "https://api.acme.example/tickets",
                "response": {"record_path": "data.items"},
            },
            "dedupe_key": "id",
        },
        "params": [],
    }
    workspace_id = await _workspace(app_engine, "trignocursor")
    await _install(app_engine, workspace_id, spec)
    gate = PostgresDeclarativeNodeGate(app_engine, registry=PluginRegistry())

    _records, watermark = await gate.run_trigger_poll(
        workspace_id,
        "custom.acme-plain",
        params={},
        credential=None,
        watermark=None,
        http=_StubHttp(_page({"id": "t-1"})),  # type: ignore[arg-type]
    )

    assert watermark is None


@pytest.mark.asyncio
async def test_an_action_node_is_not_pollable(app_engine: AsyncEngine) -> None:
    workspace_id = await _workspace(app_engine, "trigaction")
    await _install(app_engine, workspace_id)  # the action SPEC
    gate = PostgresDeclarativeNodeGate(app_engine, registry=PluginRegistry())

    with pytest.raises(KeyError, match=r"custom\.acme-tickets"):
        await gate.run_trigger_poll(
            workspace_id,
            "custom.acme-tickets",
            params={},
            credential=None,
            watermark=None,
            http=_StubHttp(),  # type: ignore[arg-type]
        )


@pytest.mark.asyncio
async def test_another_workspaces_trigger_is_not_pollable(app_engine: AsyncEngine) -> None:
    owner = await _workspace(app_engine, "trigowner")
    intruder = await _workspace(app_engine, "trigintruder")
    await _install(app_engine, owner, TRIGGER_SPEC)
    gate = PostgresDeclarativeNodeGate(app_engine, registry=PluginRegistry())

    with pytest.raises(KeyError):
        await gate.run_trigger_poll(
            intruder,
            "custom.acme-new-tickets",
            params={"project": "atlas"},
            credential=None,
            watermark=None,
            http=_StubHttp(),  # type: ignore[arg-type]
        )


@pytest.mark.asyncio
async def test_a_trigger_is_on_the_palette_as_a_trigger(app_engine: AsyncEngine) -> None:
    workspace_id = await _workspace(app_engine, "trigpalette")
    await _install(app_engine, workspace_id, TRIGGER_SPEC)

    catalog = await resolve_node_manifests(
        PluginRegistry(), workspace_id=workspace_id, engine=app_engine
    )
    manifest = catalog["custom.acme-new-tickets"]
    assert manifest.kind == "trigger"
    assert manifest.tier == "declarative"
