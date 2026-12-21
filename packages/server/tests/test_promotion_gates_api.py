"""Promotion-gate API: attaching eval suites as publish gates, the
gated-publish dispatch (candidate lands `pending_gate`, one eval run staged
per suite, the promotion workflow dispatched), the publish-status read, and
the mandatory-policy `policy_compliance` auto-attach.

The tamtree-system client is faked — it records the dispatch instead of
running the workflow (the workflow itself is covered in
`packages/engine/tests/test_promotion_workflow.py` and the gateway in
`test_promotion_gateway.py`)."""

import uuid
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from temporalio.client import Client as TemporalClient

CSRF = {"X-Tamtree-Client": "studio"}

DRAFT_DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "greet",
            "type": "tamtree.set",
            "position": [1.0, 0.0],
            "params": {"fields": {"greeting": "hello"}},
        },
    ],
    "connections": [{"from_node": "start", "to_node": "greet"}],
    "nodes_in_order": ["start", "greet"],
}


class FakeSystemClient:
    """Records `start_workflow` dispatches instead of running them."""

    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []

    async def start_workflow(
        self, workflow: Any, arg: Any, *, id: str, task_queue: str, **_: Any
    ) -> Any:
        self.started.append({"id": id, "arg": arg, "task_queue": task_queue})
        return object()


@pytest.fixture
def system_client() -> FakeSystemClient:
    return FakeSystemClient()


@pytest.fixture
def ws_app(
    engine_role_engine: AsyncEngine, app_engine: AsyncEngine, system_client: FakeSystemClient
) -> FastAPI:
    # The studio control plane (flows/flow_versions/promotion_gates + eval-run
    # staging) runs under the engine role; auth writes need the app role.
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
            temporal_system=cast(TemporalClient, system_client),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p75-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Gate Tester",
                "email": f"gate-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _create_flow(api: httpx.AsyncClient) -> str:
    resp = await api.post(
        "/api/flows", json={"name": "gated flow", "definition": DRAFT_DEFINITION}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    return cast(str, resp.json()["id"])


async def _seed_suite(
    admin_engine: AsyncEngine, ws: str, name: str, *, kind: str = "standard"
) -> str:
    """A suite with one case, seeded directly (eval-suite CRUD is the app-role
    router; this test runs the app under the engine role for studio writes)."""
    suite_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO eval_suites (id, workspace_id, name, kind)"
                " VALUES (:id, :ws, :name, :kind)"
            ),
            {"id": suite_id, "ws": ws, "name": name, "kind": kind},
        )
        await conn.execute(
            text(
                "INSERT INTO eval_cases (id, workspace_id, suite_id, name)"
                " VALUES (:id, :ws, :suite, 'c1')"
            ),
            {"id": str(uuid.uuid4()), "ws": ws, "suite": suite_id},
        )
    return suite_id


async def _workspace_id(api: httpx.AsyncClient, admin_engine: AsyncEngine, flow_id: str) -> str:
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM flows WHERE id = :id"), {"id": flow_id}
                )
            ).scalar_one()
        )


async def test_no_gate_publish_activates_inline(api: httpx.AsyncClient) -> None:
    flow_id = await _create_flow(api)
    published = await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)
    assert published.status_code == 200, published.text
    assert published.json()["published_version"] == 1
    assert published.json()["publish_status"] == "idle"


async def test_gate_crud_round_trip(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> None:
    flow_id = await _create_flow(api)
    ws = await _workspace_id(api, admin_engine, flow_id)
    suite_id = await _seed_suite(admin_engine, ws, "Refund quality")

    empty = await api.get(f"/api/flows/{flow_id}/gates")
    assert empty.json()["items"] == []

    attached = await api.put(
        f"/api/flows/{flow_id}/gates/{suite_id}", json={"threshold": 0.8}, headers=CSRF
    )
    assert attached.status_code == 200, attached.text
    assert attached.json()["threshold"] == 0.8
    assert attached.json()["suite_name"] == "Refund quality"

    listed = await api.get(f"/api/flows/{flow_id}/gates")
    assert [g["suite_id"] for g in listed.json()["items"]] == [suite_id]

    # Upsert updates the threshold in place.
    await api.put(f"/api/flows/{flow_id}/gates/{suite_id}", json={"threshold": 0.95}, headers=CSRF)
    listed = await api.get(f"/api/flows/{flow_id}/gates")
    assert listed.json()["items"][0]["threshold"] == 0.95

    # A bad threshold is rejected; an unknown suite 404s.
    bad = await api.put(
        f"/api/flows/{flow_id}/gates/{suite_id}", json={"threshold": 1.5}, headers=CSRF
    )
    assert bad.status_code == 422
    ghost = await api.put(
        f"/api/flows/{flow_id}/gates/{uuid.uuid4()}", json={"threshold": 0.9}, headers=CSRF
    )
    assert ghost.status_code == 404

    removed = await api.delete(f"/api/flows/{flow_id}/gates/{suite_id}", headers=CSRF)
    assert removed.status_code == 204
    assert (await api.get(f"/api/flows/{flow_id}/gates")).json()["items"] == []


async def test_gated_publish_stages_runs_and_dispatches(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, system_client: FakeSystemClient
) -> None:
    flow_id = await _create_flow(api)
    ws = await _workspace_id(api, admin_engine, flow_id)
    suite_id = await _seed_suite(admin_engine, ws, "Gate suite")
    await api.put(f"/api/flows/{flow_id}/gates/{suite_id}", json={"threshold": 0.9}, headers=CSRF)

    published = await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)
    assert published.status_code == 200, published.text
    # The candidate did NOT activate — it is pending the gate.
    assert published.json()["published_version"] == 0
    assert published.json()["publish_status"] == "pending_gate"

    # One eval run was staged for the suite against the candidate version.
    async with admin_engine.begin() as conn:
        runs = (
            await conn.execute(
                text(
                    "SELECT suite_id, flow_version, status FROM eval_runs"
                    " WHERE flow_id = :fid AND workspace_id = :ws"
                ),
                {"fid": flow_id, "ws": ws},
            )
        ).all()
    assert len(runs) == 1
    assert str(runs[0].suite_id) == suite_id
    assert runs[0].flow_version == 1
    assert runs[0].status == "queued"

    # The promotion workflow was dispatched with that gate.
    assert len(system_client.started) == 1
    dispatch = system_client.started[0]
    assert dispatch["id"] == f"promotion-{dispatch['arg'].version_id}"
    assert dispatch["arg"].flow_id == flow_id
    assert dispatch["arg"].candidate_version == 1
    assert [g.suite_id for g in dispatch["arg"].gates] == [suite_id]

    # The editor's publish-status reflects the running gate.
    status = await api.get(f"/api/flows/{flow_id}/publish-status")
    assert status.status_code == 200, status.text
    assert status.json()["status"] == "pending_gate"
    assert status.json()["version"] == 1
    gate = status.json()["gates"][0]
    assert gate["suite_id"] == suite_id
    assert gate["threshold"] == 0.9
    assert gate["passed"] is None  # still queued


async def test_mandatory_policy_auto_attaches_compliance_suite(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, system_client: FakeSystemClient
) -> None:
    flow_id = await _create_flow(api)
    ws = await _workspace_id(api, admin_engine, flow_id)
    # A policy_compliance suite (with a case) and a mandatory policy.
    compliance_suite = await _seed_suite(
        admin_engine, ws, "Policy compliance", kind="policy_compliance"
    )
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO policies (id, workspace_id, name, enforcement)"
                " VALUES (:id, :ws, 'No PII', 'mandatory')"
            ),
            {"id": str(uuid.uuid4()), "ws": ws},
        )

    published = await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)
    assert published.status_code == 200, published.text
    # Even with no explicit gate, the mandatory policy forced the compliance
    # suite in — the version is pending the gate, not activated.
    assert published.json()["publish_status"] == "pending_gate"
    assert len(system_client.started) == 1
    gates = system_client.started[0]["arg"].gates
    assert [g.suite_id for g in gates] == [compliance_suite]
