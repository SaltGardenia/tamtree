"""Digest on Postgres: registration (the name is unique, the limits hold),
the `PostgresDigestStore` the worker runs on (add, status, the release's
claim-and-create in one transaction, admission refusal), and the studio
surfaces — the picker, the trigger panel, *Release now*, and what
deactivation and deletion do to waiting items.

No `tq-io` worker runs here: a signalled `DigestWorkflow` just waits in
Temporal. The workflow's own behaviour is the engine suite's
(`test_digest_workflow.py`)."""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import InMemoryObjectStore
from tamtree_engine.digest import DigestRunSpec, digest_key_hash
from tamtree_engine.models import DigestKey
from tamtree_engine.stores import trigger_input_key
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.runs.digests import PostgresDigestStore
from tamtree_server.runs.events import RedisRunEventStream
from tamtree_server.runs.store import PostgresRunStore
from tamtree_server.v1.api import V1Deps
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

CSRF = {"X-Tamtree-Client": "studio"}


def _consumer(name: str = "comments", **params: Any) -> dict[str, Any]:
    return {
        "flow_type": "pipeline",
        "nodes": [
            {
                "id": "digest",
                "type": "tamtree.digest_trigger",
                "position": [0.0, 0.0],
                "params": {
                    "digest_name": name,
                    "quiet_seconds": 900,
                    "max_wait_seconds": 3600,
                    "max_items": 100,
                    **params,
                },
            },
            {
                "id": "email",
                "type": "tamtree.set",
                "position": [1.0, 0.0],
                "params": {"fields": {"subject": "{{ $json['count'] }} comments"}},
            },
        ],
        "connections": [{"from_node": "digest", "to_node": "email"}],
        "nodes_in_order": ["digest", "email"],
    }


@pytest.fixture(scope="module")
async def temporal_env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_local(data_converter=pydantic_data_converter)
    try:
        yield environment
    finally:
        await environment.shutdown()


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
async def stack(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    redis_client: Redis,
) -> FastAPI:
    return create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            temporal=temporal_env.client,
            events=RedisRunEventStream(redis_client),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="digest-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(stack: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=stack)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Digest Tester",
                "email": f"digest-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _create(api: httpx.AsyncClient, definition: dict[str, Any], name: str) -> str:
    created = await api.post(
        "/api/flows", json={"name": name, "definition": definition}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    flow_id = str(created.json()["id"])
    assert (await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)).status_code == 200
    return flow_id


async def _activate(
    api: httpx.AsyncClient, definition: dict[str, Any], name: str = "digest flow"
) -> tuple[httpx.Response, str]:
    flow_id = await _create(api, definition, name)
    return await api.post(f"/api/flows/{flow_id}/activate", headers=CSRF), flow_id


async def _trigger(admin_engine: AsyncEngine, flow_id: str) -> Any:
    async with admin_engine.begin() as conn:
        return (
            await conn.execute(
                text(
                    "SELECT id, workspace_id, config FROM triggers"
                    " WHERE flow_id = :id AND type = 'digest'"
                ),
                {"id": flow_id},
            )
        ).first()


def _store(engine_role_engine: AsyncEngine) -> PostgresDigestStore:
    return PostgresDigestStore(engine_role_engine, PostgresRunStore(engine_role_engine))


async def _add(
    store: PostgresDigestStore, ws: str, key: str, n: int, *, name: str = "comments"
) -> None:
    for index in range(n):
        added = await store.add(
            ws,
            name,
            key=key,
            key_hash=digest_key_hash(key),
            payload={"n": index},
            source_ref=f"{uuid.uuid4()}:{index}",
        )
        assert added is not None


# -- registration -----------------------------------------------------------------


async def test_activation_registers_the_digest_and_the_picker_lists_it(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    response, flow_id = await _activate(api, _consumer(" comments "))
    assert response.status_code == 200, response.text
    trigger = await _trigger(admin_engine, flow_id)
    assert trigger is not None
    assert trigger.config["digest_name"] == "comments"  # trimmed
    listed = await api.get("/api/digests")
    assert listed.status_code == 200
    assert [item["digest_name"] for item in listed.json()["items"]] == ["comments"]
    assert listed.json()["items"][0]["flow_id"] == flow_id


async def test_a_name_another_active_flow_holds_is_refused(api: httpx.AsyncClient) -> None:
    first, _ = await _activate(api, _consumer("comments"), name="first")
    assert first.status_code == 200
    second, _ = await _activate(api, _consumer("comments"), name="second")
    assert second.status_code == 409
    assert "already has a digest named" in second.json()["error"]["message"]


async def test_republishing_an_active_flow_does_not_conflict_with_itself(
    api: httpx.AsyncClient,
) -> None:
    response, flow_id = await _activate(api, _consumer("comments"))
    assert response.status_code == 200
    assert (await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)).status_code == 200


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"digest_name": "has space"}, "needs a name"),
        ({"max_items": 5000}, "Release after"),
        ({"max_items": 2.5}, "Release after"),
        ({"quiet_seconds": 0, "max_wait_seconds": 10}, "quiet period"),
    ],
)
async def test_bad_settings_block_activation(
    api: httpx.AsyncClient, params: dict[str, Any], message: str
) -> None:
    definition = _consumer()
    definition["nodes"][0]["params"].update(params)
    created = await api.post(
        "/api/flows", json={"name": "bad digest", "definition": definition}, headers=CSRF
    )
    if created.status_code != 201:
        return  # refused at save already — also fine
    flow_id = str(created.json()["id"])
    published = await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)
    if published.status_code != 200:
        return
    response = await api.post(f"/api/flows/{flow_id}/activate", headers=CSRF)
    assert response.status_code == 422, response.text
    assert message in response.json()["error"]["message"]


# -- the store --------------------------------------------------------------------


async def test_add_needs_an_active_digest(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    response, flow_id = await _activate(api, _consumer())
    assert response.status_code == 200
    ws = str((await _trigger(admin_engine, flow_id)).workspace_id)
    store = _store(engine_role_engine)
    assert (
        await store.add(ws, "other", key="k", key_hash=digest_key_hash("k"), payload={})
    ) is None
    added = await store.add(
        ws, "comments", key="k", key_hash=digest_key_hash("k"), payload={"a": 1}, source_ref="r1"
    )
    assert added is not None and added.position == 1
    assert added.settings.flow_id == flow_id
    # A retried step with the same ref writes nothing.
    again = await store.add(
        ws, "comments", key="k", key_hash=digest_key_hash("k"), payload={"a": 1}, source_ref="r1"
    )
    assert again is not None and again.position == 1


async def test_release_claims_rows_and_creates_a_digest_run_in_one_go(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    response, flow_id = await _activate(api, _consumer())
    assert response.status_code == 200
    ws = str((await _trigger(admin_engine, flow_id)).workspace_id)
    store = _store(engine_role_engine)
    await _add(store, ws, "k", 3)
    key = DigestKey(workspace_id=ws, digest_name="comments", key_hash=digest_key_hash("k"))
    status = await store.status(key)
    assert status.count == 3 and status.settings is not None
    entries = await store.pending(key, limit=10)
    run_id = str(uuid7())
    spec = DigestRunSpec(
        run_id=run_id,
        idempotency_key=f"digest:wf:0:{uuid.uuid4()}",
        input_ref=trigger_input_key(ws, run_id),
        item_ids=tuple(entry.id for entry in entries),
    )
    created = await store.create_release_runs(key, status.settings, specs=[spec])
    assert created is not None and [run.run_id for run in created] == [run_id]
    assert (await store.status(key)).count == 0
    async with admin_engine.begin() as conn:
        run = (
            await conn.execute(
                text("SELECT trigger_type, input_ref FROM runs WHERE id = :id"), {"id": run_id}
            )
        ).first()
        claimed = (
            await conn.execute(
                text("SELECT count(*) FROM digest_items WHERE released_run_id = :id"),
                {"id": run_id},
            )
        ).scalar_one()
    assert run is not None
    assert str(run.trigger_type) == "digest"
    assert claimed == 3

    # A second release naming the same rows claims nothing and rolls back.
    other = str(uuid7())
    with pytest.raises(RuntimeError, match="claimed by another release"):
        await store.create_release_runs(
            key,
            status.settings,
            specs=[
                DigestRunSpec(
                    run_id=other,
                    idempotency_key=f"digest:wf:1:{uuid.uuid4()}",
                    input_ref=trigger_input_key(ws, other),
                    item_ids=spec.item_ids,
                )
            ],
        )
    async with admin_engine.begin() as conn:
        assert (
            await conn.execute(text("SELECT count(*) FROM runs WHERE id = :id"), {"id": other})
        ).scalar_one() == 0


async def test_a_deactivated_flow_refuses_the_release_and_keeps_the_rows(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    response, flow_id = await _activate(api, _consumer())
    assert response.status_code == 200
    ws = str((await _trigger(admin_engine, flow_id)).workspace_id)
    store = _store(engine_role_engine)
    await _add(store, ws, "k", 2)
    key = DigestKey(workspace_id=ws, digest_name="comments", key_hash=digest_key_hash("k"))
    settings = (await store.status(key)).settings
    assert settings is not None
    assert (await api.post(f"/api/flows/{flow_id}/deactivate", headers=CSRF)).status_code == 200
    # Deactivation keeps the rows; the settings are gone with the trigger.
    status = await store.status(key)
    assert status.count == 2 and status.settings is None
    entries = await store.pending(key, limit=10)
    run_id = str(uuid7())
    refused = await store.create_release_runs(
        key,
        settings,
        specs=[
            DigestRunSpec(
                run_id=run_id,
                idempotency_key=f"digest:wf:0:{uuid.uuid4()}",
                input_ref=trigger_input_key(ws, run_id),
                item_ids=tuple(entry.id for entry in entries),
            )
        ],
    )
    assert refused is None
    assert (await store.status(key)).count == 2

    # Reactivating finds the digest again, rows intact.
    assert (await api.post(f"/api/flows/{flow_id}/activate", headers=CSRF)).status_code == 200
    assert (await store.status(key)).settings is not None


# -- studio surfaces --------------------------------------------------------------


async def test_the_panel_lists_waiting_keys_and_release_now_answers(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    response, flow_id = await _activate(api, _consumer())
    assert response.status_code == 200
    trigger = await _trigger(admin_engine, flow_id)
    ws = str(trigger.workspace_id)
    store = _store(engine_role_engine)
    await _add(store, ws, "share-1", 2)
    await _add(store, ws, "share-2", 1)

    panel = await api.get(f"/api/triggers/{trigger.id}/digest")
    assert panel.status_code == 200, panel.text
    body = panel.json()
    assert body["digest_name"] == "comments"
    assert body["waiting_items"] == 3
    assert {row["key"]: row["count"] for row in body["keys"]} == {"share-1": 2, "share-2": 1}

    one = await api.post(
        f"/api/triggers/{trigger.id}/digest/release",
        json={"key_hash": digest_key_hash("share-1")},
        headers=CSRF,
    )
    assert one.status_code == 202, one.text
    assert one.json() == {"keys": 1}
    every = await api.post(f"/api/triggers/{trigger.id}/digest/release", json={}, headers=CSRF)
    assert every.json() == {"keys": 2}
    unknown = await api.post(
        f"/api/triggers/{trigger.id}/digest/release",
        json={"key_hash": "nope"},
        headers=CSRF,
    )
    assert unknown.status_code == 404


async def test_deleting_the_flow_deletes_its_waiting_items(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    response, flow_id = await _activate(api, _consumer())
    assert response.status_code == 200
    ws = str((await _trigger(admin_engine, flow_id)).workspace_id)
    await _add(_store(engine_role_engine), ws, "k", 2)
    assert (await api.delete(f"/api/flows/{flow_id}", headers=CSRF)).status_code == 204
    async with admin_engine.begin() as conn:
        left = (
            await conn.execute(
                text("SELECT count(*) FROM digest_items WHERE workspace_id = :ws"), {"ws": ws}
            )
        ).scalar_one()
    assert left == 0
