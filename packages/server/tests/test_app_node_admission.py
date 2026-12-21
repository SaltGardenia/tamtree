"""An App node's pin must resolve before the flow is saved (batch 6).

`app@version#entrypoint` is what stops a merge to the App's repo from changing
a live flow — which also makes it the reference most likely to go stale: an App
deleted, a version that was never published, an entrypoint renamed in v4 by
someone looking at v4. Each is silent until the step runs, and a run is the
worst place to find out, so admission asks the database instead.
"""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import FlowDefinition
from tamtree_kernel.flowdef import NodeInstance
from tamtree_server.v1.api import ApiError, _check_app_attachment

MANIFEST = '{"name": "pricing", "language": "python", "entrypoints": ["price_order"]}'


async def _seed(
    engine: AsyncEngine,
    *,
    versions: list[tuple[int, list[str], str]],
) -> tuple[str, str]:
    """A workspace with one App and the versions a case needs."""
    workspace_id = str(uuid.uuid4())
    app_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'apps', :slug)"),
            {"id": workspace_id, "slug": f"apps-{uuid.uuid4().hex[:10]}"},
        )
        # The tenant policy is FORCE RLS with the USING expression doubling as
        # the insert check, so the seed writes inside the same scope a request
        # would — which is also what makes the cross-workspace case below real.
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO apps (id, workspace_id, slug, name, language)"
                " VALUES (:id, :ws, :slug, 'Pricing engine', 'python')"
            ),
            {"id": app_id, "ws": workspace_id, "slug": f"pricing-{uuid.uuid4().hex[:8]}"},
        )
        for version, entrypoints, status in versions:
            await conn.execute(
                text(
                    "INSERT INTO app_versions"
                    " (app_id, workspace_id, version, content_hash, manifest,"
                    "  entrypoints, status)"
                    " VALUES (:app, :ws, :version, :hash, CAST(:manifest AS jsonb),"
                    "  :entrypoints, :status)"
                ),
                {
                    "app": app_id,
                    "ws": workspace_id,
                    "version": version,
                    "hash": f"{version:064d}",
                    "manifest": MANIFEST,
                    "entrypoints": entrypoints,
                    "status": status,
                },
            )
    return workspace_id, app_id


def _flow(app_id: str, version: str, entrypoint: str) -> FlowDefinition:
    return FlowDefinition(
        flow_type="pipeline",
        nodes=[
            NodeInstance(
                id="app-step",
                type="tamtree.app",
                params={"app_id": app_id, "app_version": version, "entrypoint": entrypoint},
                position=(0.0, 0.0),
            )
        ],
        connections=[],
        nodes_in_order=["app-step"],
    )


async def _check(engine: AsyncEngine, workspace_id: str, definition: FlowDefinition) -> None:
    """Run the check the way a save does: inside the caller's workspace scope,
    which is what makes another tenant's App invisible rather than wrong."""
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await _check_app_attachment(conn, definition)


@pytest.mark.asyncio
async def test_a_resolvable_pin_passes(app_engine: AsyncEngine) -> None:
    ws, app_id = await _seed(app_engine, versions=[(1, ["price_order"], "ready")])
    await _check(app_engine, ws, _flow(app_id, "1", "price_order"))


@pytest.mark.asyncio
async def test_a_version_still_building_is_allowed_through(app_engine: AsyncEngine) -> None:
    """Publish the App, wire the node, publish the flow is the ordinary order of
    work, and Pipeline B takes a minute. Refusing here would make the obvious
    sequence the wrong one."""
    ws, app_id = await _seed(app_engine, versions=[(1, ["price_order"], "building")])
    await _check(app_engine, ws, _flow(app_id, "1", "price_order"))


@pytest.mark.asyncio
async def test_a_version_that_failed_to_build_is_refused(app_engine: AsyncEngine) -> None:
    ws, app_id = await _seed(app_engine, versions=[(1, ["price_order"], "failed")])
    with pytest.raises(ApiError) as excinfo:
        await _check(app_engine, ws, _flow(app_id, "1", "price_order"))
    assert excinfo.value.status == 422
    assert "failed to build" in excinfo.value.message


@pytest.mark.asyncio
async def test_an_unpublished_version_says_so(app_engine: AsyncEngine) -> None:
    ws, app_id = await _seed(app_engine, versions=[(1, ["price_order"], "ready")])
    with pytest.raises(ApiError) as excinfo:
        await _check(app_engine, ws, _flow(app_id, "4", "price_order"))
    assert "version 4" in excinfo.value.message
    assert "has not been published" in excinfo.value.message


@pytest.mark.asyncio
async def test_an_app_from_another_workspace_is_simply_not_there(
    app_engine: AsyncEngine,
) -> None:
    """RLS, not a permission message: a tenant learns nothing about another
    tenant's inventory, not even that an id is taken."""
    _, app_id = await _seed(app_engine, versions=[(1, ["price_order"], "ready")])
    other, _ = await _seed(app_engine, versions=[(1, ["price_order"], "ready")])
    with pytest.raises(ApiError) as excinfo:
        await _check(app_engine, other, _flow(app_id, "1", "price_order"))
    assert "doesn't exist in this workspace" in excinfo.value.message


@pytest.mark.asyncio
async def test_a_renamed_entrypoint_names_what_the_version_does_offer(
    app_engine: AsyncEngine,
) -> None:
    ws, app_id = await _seed(app_engine, versions=[(1, ["price_order", "quote"], "ready")])
    with pytest.raises(ApiError) as excinfo:
        await _check(app_engine, ws, _flow(app_id, "1", "reprice"))
    assert "no entrypoint 'reprice'" in excinfo.value.message
    assert "price_order, quote" in excinfo.value.message


@pytest.mark.asyncio
async def test_a_half_filled_pin_is_refused_before_any_query(app_engine: AsyncEngine) -> None:
    ws, app_id = await _seed(app_engine, versions=[(1, ["price_order"], "ready")])
    with pytest.raises(ApiError) as excinfo:
        await _check(app_engine, ws, _flow(app_id, "1", ""))
    assert excinfo.value.status == 422
    assert "needs an App, a version and an entrypoint" in excinfo.value.message


@pytest.mark.asyncio
async def test_a_version_that_is_not_a_number_is_refused(app_engine: AsyncEngine) -> None:
    ws, app_id = await _seed(app_engine, versions=[(1, ["price_order"], "ready")])
    with pytest.raises(ApiError) as excinfo:
        await _check(app_engine, ws, _flow(app_id, "1.2.0", "price_order"))
    assert "whole numbers" in excinfo.value.message


@pytest.mark.asyncio
async def test_a_flow_without_app_nodes_never_queries(app_engine: AsyncEngine) -> None:
    ws, _ = await _seed(app_engine, versions=[(1, ["price_order"], "ready")])
    definition = FlowDefinition(
        flow_type="pipeline",
        nodes=[NodeInstance(id="n1", type="tamtree.noop", params={}, position=(0.0, 0.0))],
        connections=[],
        nodes_in_order=["n1"],
    )
    await _check(app_engine, ws, definition)
