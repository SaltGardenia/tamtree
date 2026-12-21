"""The App Runtime admin surface — `/api/app-runtime` (batch 3).

 asks this surface to state which tier is active, so the tests are mostly
about what it says rather than what it stores: an admin looking at a workspace
with no runtime must be told that nothing may run code here, not shown a blank
panel they will read as "fine".

Per-role authorization is covered generically by the authz-matrix suite via the
routes' `ROUTE_TABLE` entries.
"""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.apps.runtime import any_workspace_runtime
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.runs.system_schedules import APP_RUNTIME_SCHEDULE_ID
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x07" * 32

FLOOR: dict[str, Any] = {
    "runtime_class": "gvisor",
    "network_policy_enforced": True,
    "seccomp_enforced": True,
    "read_only_root_fs": True,
}


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
def app(app_engine: AsyncEngine, registry: PluginRegistry) -> FastAPI:
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=EnvelopeCrypto(ROOT_KEY),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="app-runtime-test-secret-0123456789"),
    )


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Runtime Admin",
                "email": f"runtime-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _get(api: httpx.AsyncClient) -> dict[str, Any]:
    resp = await api.get("/api/app-runtime", headers=CSRF)
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


async def _mark_ready(engine: AsyncEngine, workspace_id: str) -> None:
    """Stand in for the reconciler, which is the only thing that legitimately
    writes observed state. Until it lands, a row reaches `ready` by hand."""
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "UPDATE workspace_runtimes SET status = 'ready',"
                " endpoint = 'dns:///runtime.tenants:8443', contract_version = 1,"
                " agent_version = '0.1.0', isolation = CAST(:iso AS jsonb),"
                " last_health_at = now() WHERE workspace_id = :ws"
            ),
            {"ws": workspace_id, "iso": json.dumps(FLOOR)},
        )


async def _workspace_id(api: httpx.AsyncClient) -> str:
    resp = await api.get("/api/auth/me", headers=CSRF)
    assert resp.status_code == 200, resp.text
    return str(resp.json()["workspace_id"])


# --- what the panel says ------------------------------------------------------


async def test_a_workspace_without_a_runtime_reports_unavailable(api: httpx.AsyncClient) -> None:
    """No runtime: App steps cannot run. The tier is about App steps only; Code
    steps run in the app's own sandbox regardless."""
    body = await _get(api)
    assert body["tier"] == "unavailable"
    assert body["available"] is False
    assert body["status"] is None


async def test_requesting_a_runtime_does_not_pretend_to_have_one(
    api: httpx.AsyncClient,
) -> None:
    """The row is desired state. Nothing is provisioned until the reconciler
    provisions it, so the tier must not flip on the strength of an intention."""
    resp = await api.post("/api/app-runtime", headers=CSRF)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "requested"
    assert body["available"] is False
    assert body["tier"] == "unavailable"  # requested is not ready


async def test_a_ready_runtime_reports_the_app_runtime_tier(
    api: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    assert (await api.post("/api/app-runtime", headers=CSRF)).status_code == 201
    await _mark_ready(app_engine, await _workspace_id(api))

    body = await _get(api)
    assert body["tier"] == "app_runtime"
    assert body["available"] is True
    assert body["reason"] is None
    assert body["endpoint_host"] == "runtime.tenants"  # host only, never the port
    assert body["agent_version"] == "0.1.0"
    assert body["isolation"] == FLOOR


async def test_the_reason_names_the_condition_that_failed(
    api: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    """An admin cannot see the cluster, so "unavailable" on its own is a support
    ticket. The refusal says which condition is unmet."""
    assert (await api.post("/api/app-runtime", headers=CSRF)).status_code == 201
    body = await _get(api)
    assert body["available"] is False
    assert "requested" in (body["reason"] or "")


# --- the lifecycle ------------------------------------------------------------


async def test_asking_twice_is_a_conflict(api: httpx.AsyncClient) -> None:
    assert (await api.post("/api/app-runtime", headers=CSRF)).status_code == 201
    resp = await api.post("/api/app-runtime", headers=CSRF)
    assert resp.status_code == 409, resp.text


async def test_releasing_marks_the_row_deprovisioning(
    api: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    """The row survives the release: it is what tells the reconciler there is a
    pod to tear down. "No row" has to keep meaning "nothing is running"."""
    assert (await api.post("/api/app-runtime", headers=CSRF)).status_code == 201
    await _mark_ready(app_engine, await _workspace_id(api))

    resp = await api.delete("/api/app-runtime", headers=CSRF)
    assert resp.status_code == 204, resp.text
    body = await _get(api)
    assert body["status"] == "deprovisioning"
    # And it stops being admissible immediately, while the pod is still up.
    assert body["available"] is False


async def test_releasing_what_was_never_asked_for_is_a_404(api: httpx.AsyncClient) -> None:
    assert (await api.delete("/api/app-runtime", headers=CSRF)).status_code == 404


async def test_a_released_runtime_can_be_asked_for_again(api: httpx.AsyncClient) -> None:
    """Re-asking after a release is the same intent as asking, so it is not made
    into ceremony — the row resets to `requested`."""
    assert (await api.post("/api/app-runtime", headers=CSRF)).status_code == 201
    assert (await api.delete("/api/app-runtime", headers=CSRF)).status_code == 204
    resp = await api.post("/api/app-runtime", headers=CSRF)
    assert resp.status_code == 201, resp.text
    assert resp.json()["status"] == "requested"


# --- release channels (Pipeline A stage 8) --------------------------------------


async def test_a_new_runtime_is_on_the_stable_channel(api: httpx.AsyncClient) -> None:
    """The conservative default, and the one every existing row got by
    migration: a workspace takes a new agent build when everyone does."""
    assert (await api.post("/api/app-runtime", headers=CSRF)).status_code == 201
    assert (await _get(api))["release_channel"] == "stable"


async def test_a_workspace_can_move_onto_the_canary_channel(api: httpx.AsyncClient) -> None:
    """Desired state, like the row itself — nothing rolls here. The next
    reconcile picks the digest the channel implies."""
    assert (await api.post("/api/app-runtime", headers=CSRF)).status_code == 201
    resp = await api.patch("/api/app-runtime", json={"release_channel": "canary"}, headers=CSRF)
    assert resp.status_code == 200, resp.text
    assert resp.json()["release_channel"] == "canary"
    assert (await _get(api))["release_channel"] == "canary"


async def test_an_invented_channel_is_refused(api: httpx.AsyncClient) -> None:
    """Two values and a CHECK. A typo that reached the column would be read as
    `stable` by every reader, which is safe and silent — so it is refused at the
    surface where it can still be reported."""
    assert (await api.post("/api/app-runtime", headers=CSRF)).status_code == 201
    resp = await api.patch("/api/app-runtime", json={"release_channel": "beta"}, headers=CSRF)
    assert resp.status_code == 422, resp.text


async def test_setting_a_channel_without_a_runtime_is_a_404(api: httpx.AsyncClient) -> None:
    resp = await api.patch("/api/app-runtime", json={"release_channel": "canary"}, headers=CSRF)
    assert resp.status_code == 404, resp.text


async def test_every_mutation_is_audited(api: httpx.AsyncClient, app_engine: AsyncEngine) -> None:
    """Moving a tenant onto a different execution substrate is an act an owner
    should be able to find later — and so is putting them on a build
    nobody else is running yet."""
    assert (await api.post("/api/app-runtime", headers=CSRF)).status_code == 201
    assert (
        await api.patch("/api/app-runtime", json={"release_channel": "canary"}, headers=CSRF)
    ).status_code == 200
    assert (await api.delete("/api/app-runtime", headers=CSRF)).status_code == 204
    workspace_id = await _workspace_id(api)
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        actions = [
            row.action
            for row in (
                await conn.execute(
                    text(
                        "SELECT action FROM audit_log WHERE workspace_id = :ws"
                        " AND action LIKE 'app_runtime.%' ORDER BY created_at"
                    ),
                    {"ws": workspace_id},
                )
            ).all()
        ]
    assert actions == [
        "app_runtime.requested",
        "app_runtime.channel_changed",
        "app_runtime.released",
    ]


# --- the egress it actually has (batch 5) -------------------------------------


async def test_the_panel_says_an_unset_allowlist_means_nothing_not_everything(
    api: httpx.AsyncClient,
) -> None:
    """The one place the two tiers genuinely disagree, and the reason this note
    exists at all. An unset egress policy reads as *unrestricted* in the
    subprocess sandbox; behind the gateway it is an empty allowlist, because a
    gateway is an allowlist. An admin reading `[]` should not have to guess
    which of the two they are looking at."""
    assert (await api.post("/api/app-runtime", headers=CSRF)).status_code == 201

    body = await _get(api)

    assert body["egress_allowlist"] == []
    assert "cannot reach any" in body["egress_note"]


async def test_the_panel_shows_the_workspace_egress_policy(api: httpx.AsyncClient) -> None:
    """One list, set in one place, governing both tiers: the App Runtime's
    gateway is rendered from the same `code_egress_policies` bound the editor
    checks a Code step against at save time."""
    assert (await api.post("/api/app-runtime", headers=CSRF)).status_code == 201
    put = await api.put(
        "/api/code-egress-policy",
        json={"allowed_hosts": ["api.example.com"], "allow_full": True},
        headers=CSRF,
    )
    assert put.status_code == 200, put.text

    body = await _get(api)

    assert body["egress_allowlist"] == ["api.example.com"]
    assert "not available in this tier" in body["egress_note"]
    # And the protocol ceiling, which is the one an author cannot infer from the
    # list: the pod's single route out is an HTTP proxy, so a raw socket to a
    # host on this very list does not connect.
    assert "raw socket" in body["egress_note"]


async def test_a_workspace_is_told_its_own_gateway_port(api: httpx.AsyncClient) -> None:
    """Not a credential — the gateway authenticates nobody, and what makes the
    port a tenant boundary is the CNI rule on the pod's own side. It is here
    because it is the first question of any egress support ticket."""
    resp = await api.post("/api/app-runtime", headers=CSRF)

    assert resp.status_code == 201
    assert 15001 <= resp.json()["egress_port"] <= 32767


# --- Asking for a runtime ensures its reconcile -------------------


class _RecordingTemporal:
    def __init__(self) -> None:
        self.created: list[str] = []

    async def create_schedule(self, schedule_id: str, schedule: Any) -> None:
        self.created.append(schedule_id)


async def test_asking_for_a_runtime_ensures_the_reconcile_schedule(
    app_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    temporal = _RecordingTemporal()
    app = create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=EnvelopeCrypto(ROOT_KEY),
            temporal_system=temporal,  # type: ignore[arg-type]
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="app-runtime-test-secret-0123456789"),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Runtime Admin",
                "email": f"runtime-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        asked = await client.post("/api/app-runtime", headers=CSRF)
        assert asked.status_code == 201, asked.text
    assert temporal.created == [APP_RUNTIME_SCHEDULE_ID]


async def test_the_boot_sees_a_requested_runtime(
    api: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    """What lets the next boot keep the Schedule the request installed."""
    assert (await api.post("/api/app-runtime", headers=CSRF)).status_code == 201
    assert await any_workspace_runtime(app_engine)
