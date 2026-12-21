"""(.D) compute-isolation entitlement gate: a hosted deployment
refuses Code nodes / network egress on the shared `SubprocessToolRuntime` via
the `EntitlementGate`; core (`AllowAllEntitlementGate`) is unaffected. A denial
leaves an `entitlement.denied` audit row committed independently of the aborted
publish/run transaction."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.defaults import AllowAllEntitlementGate
from tamtree_kernel.flowdef import NodeInstance
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_server.v1.api import ApiError, check_compute_entitlements


class _Gate:
    """Stub control-plane gate: forbids the named features, allows the rest."""

    def __init__(self, *forbidden: str) -> None:
        self._forbidden = set(forbidden)

    async def check(self, workspace_id: str, feature: str) -> bool:
        return feature not in self._forbidden


def _registry(gate: object) -> PluginRegistry:
    registry = PluginRegistry()
    registry.register_hook("entitlement_gate", gate)
    return registry


def _app_flow() -> FlowDefinition:
    return FlowDefinition(
        flow_type="pipeline",
        nodes=[
            NodeInstance(
                id="n1",
                type="tamtree.app",
                params={"app_id": str(uuid.uuid4()), "app_version": "1", "entrypoint": "run"},
                position=(0.0, 0.0),
            )
        ],
        connections=[],
        nodes_in_order=["n1"],
    )


def _flow(*, code: bool, allow_network: bool = False) -> FlowDefinition:
    node_type = "tamtree.code" if code else "tamtree.noop"
    params = {"code": "items", "allow_network": allow_network} if code else {}
    return FlowDefinition(
        flow_type="pipeline",
        nodes=[NodeInstance(id="n1", type=node_type, params=params, position=(0.0, 0.0))],
        connections=[],
        nodes_in_order=["n1"],
    )


async def _seed_ws(engine: AsyncEngine) -> str:
    workspace_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'ent', :slug)"),
            {"id": workspace_id, "slug": f"ent-{uuid.uuid4().hex[:10]}"},
        )
    return workspace_id


def _ctx(workspace_id: str) -> WorkspaceContext:
    return WorkspaceContext(
        workspace_id=workspace_id, principal="user:x", role="owner", scopes=["*"]
    )


async def _denied_features(engine: AsyncEngine, workspace_id: str) -> list[str]:
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        rows = (
            await conn.execute(
                text(
                    "SELECT metadata->>'feature' AS feature FROM audit_log"
                    " WHERE workspace_id = :ws AND action = 'entitlement.denied'"
                    " AND outcome = 'denied' ORDER BY created_at"
                ),
                {"ws": workspace_id},
            )
        ).all()
    return [row.feature for row in rows]


@pytest.mark.asyncio
async def test_allow_all_permits_code_node(app_engine: AsyncEngine) -> None:
    ws = await _seed_ws(app_engine)
    # Core default gate allows even a network-enabled Code node — no raise, no row.
    await check_compute_entitlements(
        app_engine,
        _ctx(ws),
        registry=_registry(AllowAllEntitlementGate()),
        definition=_flow(code=True, allow_network=True),
    )
    assert await _denied_features(app_engine, ws) == []


@pytest.mark.asyncio
async def test_forbidden_code_node_is_refused_and_audited(app_engine: AsyncEngine) -> None:
    ws = await _seed_ws(app_engine)
    with pytest.raises(ApiError) as excinfo:
        await check_compute_entitlements(
            app_engine,
            _ctx(ws),
            registry=_registry(_Gate("code_node")),
            definition=_flow(code=True),
        )
    assert excinfo.value.status == 403
    assert excinfo.value.code == "entitlement_denied"
    # The denial row committed in its own transaction even though a real caller's
    # publish/run transaction rolls back on the 403.
    assert await _denied_features(app_engine, ws) == ["code_node"]


@pytest.mark.asyncio
async def test_plain_flow_is_never_gated(app_engine: AsyncEngine) -> None:
    ws = await _seed_ws(app_engine)
    # A flow with no Code node passes even under a deny-all gate.
    await check_compute_entitlements(
        app_engine,
        _ctx(ws),
        registry=_registry(_Gate("code_node", "network_egress")),
        definition=_flow(code=False),
    )
    assert await _denied_features(app_engine, ws) == []


@pytest.mark.asyncio
async def test_network_egress_is_gated_independently(app_engine: AsyncEngine) -> None:
    ws = await _seed_ws(app_engine)
    reg = _registry(_Gate("network_egress"))  # code_node allowed, network forbidden
    # A plain Code node (no network) is allowed under this tier.
    await check_compute_entitlements(
        app_engine, _ctx(ws), registry=reg, definition=_flow(code=True)
    )
    assert await _denied_features(app_engine, ws) == []
    # A network-enabled Code node is refused on the stricter feature.
    with pytest.raises(ApiError) as excinfo:
        await check_compute_entitlements(
            app_engine,
            _ctx(ws),
            registry=reg,
            definition=_flow(code=True, allow_network=True),
        )
    assert excinfo.value.status == 403
    assert await _denied_features(app_engine, ws) == ["network_egress"]


# --- The App node (batch 6) ---------------------------------------


@pytest.mark.asyncio
async def test_an_app_node_needs_the_app_runtime_entitlement(app_engine: AsyncEngine) -> None:
    """The tier's marquee node, and its upgrade prompt. Unlike the Code node
    there is no lift to evaluate: an App is an image built for this workspace's
    runtime, so a plan without the runtime has nowhere to run it at all."""
    ws = await _seed_ws(app_engine)
    with pytest.raises(ApiError) as excinfo:
        await check_compute_entitlements(
            app_engine,
            _ctx(ws),
            registry=_registry(_Gate("app_runtime")),
            definition=_app_flow(),
        )
    assert excinfo.value.status == 403
    assert excinfo.value.code == "entitlement_denied"
    assert await _denied_features(app_engine, ws) == ["app_runtime"]


@pytest.mark.asyncio
async def test_an_app_node_passes_on_the_oss_gate(app_engine: AsyncEngine) -> None:
    ws = await _seed_ws(app_engine)
    await check_compute_entitlements(
        app_engine,
        _ctx(ws),
        registry=_registry(AllowAllEntitlementGate()),
        definition=_app_flow(),
    )
    assert await _denied_features(app_engine, ws) == []


@pytest.mark.asyncio
async def test_the_app_node_is_gated_independently_of_the_code_node(
    app_engine: AsyncEngine,
) -> None:
    """A plan may include the App Runtime and not inline Code steps, or the
    reverse. They are two features because they are two products."""
    ws = await _seed_ws(app_engine)
    await check_compute_entitlements(
        app_engine,
        _ctx(ws),
        registry=_registry(_Gate("code_node", "network_egress")),
        definition=_app_flow(),
    )
    assert await _denied_features(app_engine, ws) == []
