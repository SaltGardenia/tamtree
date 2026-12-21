"""Workspace egress-policy admin surface (`/api/code-egress-policy`).

Per-role authorization (admin-only, viewers/editors 403) is covered generically
by the authz-matrix suite via the routes' `ROUTE_TABLE` entries. Here:
the read/set/clear round-trip, host normalisation and validation, and — the
point of building this at all — that a policy set through the API is the same
bound `test-code` enforces, so an admin can now actually turn it on.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x05" * 32

CODE_FLOW: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "run",
            "type": "tamtree.code",
            "position": [1.0, 0.0],
            "params": {"language": "python", "code": "items = items"},
        },
    ],
    "connections": [{"from_node": "start", "to_node": "run"}],
    "nodes_in_order": ["start", "run"],
}


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
def app(
    engine_role_engine: AsyncEngine, app_engine: AsyncEngine, registry: PluginRegistry
) -> FastAPI:
    # `db=app_engine`: the egress policy is owned by the app control plane
    # (migration 0046). The studio flow surface still reaches it read-only.
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=EnvelopeCrypto(ROOT_KEY),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="egress-test-secret-0123456789abc"),
    )


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Egress Admin",
                "email": f"egress-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _get(api: httpx.AsyncClient) -> dict[str, Any]:
    resp = await api.get("/api/code-egress-policy", headers=CSRF)
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


async def _put(api: httpx.AsyncClient, **body: Any) -> httpx.Response:
    return await api.put("/api/code-egress-policy", json=body, headers=CSRF)


# --- the round-trip -----------------------------------------------------------


async def test_default_is_unrestricted(api: httpx.AsyncClient) -> None:
    body = await _get(api)
    assert body == {
        "restricted": False,
        "allowed_hosts": [],
        "allow_full": True,
        "updated_at": None,
        "updated_by": None,
    }


async def test_setting_and_reading_back_the_policy(api: httpx.AsyncClient) -> None:
    resp = await _put(api, allowed_hosts=["api.example.com"], allow_full=False)
    assert resp.status_code == 200, resp.text

    body = await _get(api)
    assert body["restricted"] is True
    assert body["allowed_hosts"] == ["api.example.com"]
    assert body["allow_full"] is False
    assert body["updated_at"] is not None
    assert body["updated_by"] is not None  # the acting user, recorded


async def test_a_second_put_replaces_the_policy_whole(api: httpx.AsyncClient) -> None:
    await _put(api, allowed_hosts=["a.example.com", "b.example.com"], allow_full=False)
    await _put(api, allowed_hosts=["c.example.com"], allow_full=True)
    body = await _get(api)
    assert body["allowed_hosts"] == ["c.example.com"]
    assert body["allow_full"] is True


async def test_clearing_returns_to_unrestricted(api: httpx.AsyncClient) -> None:
    await _put(api, allowed_hosts=["api.example.com"], allow_full=False)
    resp = await api.delete("/api/code-egress-policy", headers=CSRF)
    assert resp.status_code == 204, resp.text
    assert (await _get(api))["restricted"] is False


# --- normalisation + validation -----------------------------------------------


async def test_hosts_are_normalised_like_a_node_allowlist(api: httpx.AsyncClient) -> None:
    # A pasted URL is stored as the bare host, matching how a node's own hosts
    # normalise — so the policy compares against the same form it enforces.
    await _put(api, allowed_hosts=["https://API.Example.com/v1/path"], allow_full=True)
    assert (await _get(api))["allowed_hosts"] == ["api.example.com"]


async def test_a_wildcard_host_is_refused(api: httpx.AsyncClient) -> None:
    resp = await _put(api, allowed_hosts=["*.example.com"], allow_full=True)
    assert resp.status_code == 422, resp.text
    assert "plain hostname" in resp.json()["error"]["message"]


@pytest.mark.parametrize(
    "host",
    [
        "169.254.169.254",
        "10.0.0.5",
        "localhost",
        "postgres",
        "svc.cluster.local",
        "api.default.svc",
        "metadata.google.internal",
    ],
)
async def test_a_non_public_host_is_refused(api: httpx.AsyncClient, host: str) -> None:
    """The list reaches the shared gateway in the control-plane
    namespace, so a name that only resolves inside our network is refused."""
    resp = await _put(api, allowed_hosts=[host], allow_full=False)
    assert resp.status_code == 422, resp.text
    assert "Only public websites" in resp.json()["error"]["message"]


# --- the point: the API policy is the enforced bound --------------------------


async def test_a_policy_set_here_blocks_a_test_code_run(api: httpx.AsyncClient) -> None:
    # Tighten to allow only api.example.com, no full access. Then a Code node
    # asking for `full` must be refused by test-code — proving the admin surface
    # controls the same bound the runtime enforces (not a second, dead setting).
    await _put(api, allowed_hosts=["api.example.com"], allow_full=False)

    flow = await api.post(
        "/api/flows", json={"name": "egress", "definition": CODE_FLOW}, headers=CSRF
    )
    assert flow.status_code == 201, flow.text
    flow_id = flow.json()["id"]

    resp = await api.post(
        f"/api/flows/{flow_id}/nodes/run/test-code",
        json={"language": "python", "code": "items = items", "network": "full"},
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text
    assert "full internet access" in resp.json()["error"]["message"]

    # And an allowed host on the allowlist is accepted by the same gate.
    ok = await api.post(
        f"/api/flows/{flow_id}/nodes/run/test-code",
        json={
            "language": "python",
            "code": "items = items",
            "network": "allowlist",
            "network_hosts": ["api.example.com"],
        },
        headers=CSRF,
    )
    # 200 (ran) — the point is only that the egress gate did not 422 it.
    assert ok.status_code == 200, ok.text
