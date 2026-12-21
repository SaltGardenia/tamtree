"""Draft history through the studio API:
saves record checkpoints with their author, a removal keeps the state
before it, rollback records its source, the list carries publish markers, and
the two restores (whole flow, one step — including a deleted one) write back
through the save path as `restore` revisions, refusing a code-managed flow
without the override."""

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
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from temporalio.client import Client as TemporalClient

CSRF = {"X-Tamtree-Client": "studio"}


def _definition(**fields: str) -> dict[str, Any]:
    return {
        "flow_type": "pipeline",
        "nodes": [
            {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
            {
                "id": "seed",
                "type": "tamtree.set",
                "position": [1.0, 0.0],
                "params": {"fields": dict(fields)},
            },
        ],
        "connections": [{"from_node": "start", "to_node": "seed"}],
        "nodes_in_order": ["start", "seed"],
    }


def _without_seed() -> dict[str, Any]:
    definition = _definition()
    definition["nodes"] = definition["nodes"][:1]
    definition["connections"] = []
    definition["nodes_in_order"] = ["start"]
    return definition


class FakeSystemClient:
    async def start_workflow(self, *_: Any, **__: Any) -> Any:
        return object()


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
def ws_app(
    engine_role_engine: AsyncEngine, app_engine: AsyncEngine, registry: PluginRegistry
) -> FastAPI:
    return create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
            temporal_system=cast(TemporalClient, FakeSystemClient()),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="draft-history-secret-0123456789ab"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Draft Editor",
                "email": f"drafts-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _create_flow(api: httpx.AsyncClient, definition: dict[str, Any]) -> str:
    resp = await api.post(
        "/api/flows",
        json={"name": f"drafts {uuid.uuid4().hex[:6]}", "definition": definition},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return cast(str, resp.json()["id"])


async def _save(api: httpx.AsyncClient, flow_id: str, definition: dict[str, Any]) -> None:
    resp = await api.put(f"/api/flows/{flow_id}", json={"definition": definition}, headers=CSRF)
    assert resp.status_code == 200, resp.text


async def _list(api: httpx.AsyncClient, flow_id: str) -> dict[str, Any]:
    resp = await api.get(f"/api/flows/{flow_id}/drafts")
    assert resp.status_code == 200, resp.text
    return cast(dict[str, Any], resp.json())


async def _draft(api: httpx.AsyncClient, flow_id: str) -> dict[str, Any]:
    resp = await api.get(f"/api/flows/{flow_id}")
    assert resp.status_code == 200, resp.text
    return cast(dict[str, Any], resp.json()["definition"])


async def test_saves_list_newest_first_with_author_and_summary(api: httpx.AsyncClient) -> None:
    flow_id = await _create_flow(api, _definition(a="1", b="2"))
    await _save(api, flow_id, _definition(a="1", b="2", c="3"))  # coalesces into one checkpoint
    await _save(api, flow_id, _definition(a="1"))  # removes b and c: splits
    items = (await _list(api, flow_id))["items"]
    assert [i["source"] for i in items] == ["editor", "editor", "baseline"]
    assert items[0]["author_name"] == "Draft Editor"
    assert items[0]["summary"] == {"nodes_changed": ["seed"], "params_removed": {"seed": 1}}

    detail = await api.get(f"/api/flows/{flow_id}/drafts/{items[1]['id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["definition"]["nodes"][1]["params"] == {
        "fields": {"a": "1", "b": "2", "c": "3"}
    }


async def test_restore_puts_the_whole_draft_back_and_records_it(api: httpx.AsyncClient) -> None:
    flow_id = await _create_flow(api, _definition(a="1", b="2"))
    await _save(api, flow_id, _definition())  # the accident
    baseline = (await _list(api, flow_id))["items"][-1]

    resp = await api.post(
        f"/api/flows/{flow_id}/drafts/{baseline['id']}/restore", json={}, headers=CSRF
    )
    assert resp.status_code == 200, resp.text
    assert (await _draft(api, flow_id))["nodes"][1]["params"] == {"fields": {"a": "1", "b": "2"}}
    newest = (await _list(api, flow_id))["items"][0]
    assert (newest["source"], newest["restored_from"]) == ("restore", baseline["id"])


async def test_restore_step_brings_back_settings_and_keeps_position(
    api: httpx.AsyncClient,
) -> None:
    flow_id = await _create_flow(api, _definition(a="1"))
    cleared = _definition()
    cleared["nodes"][1]["position"] = [9.0, 9.0]
    await _save(api, flow_id, cleared)
    baseline = (await _list(api, flow_id))["items"][-1]

    resp = await api.post(
        f"/api/flows/{flow_id}/drafts/{baseline['id']}/restore-step",
        json={"node_id": "seed"},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    seed = (await _draft(api, flow_id))["nodes"][1]
    assert seed["params"] == {"fields": {"a": "1"}}
    assert seed["position"] == [9.0, 9.0]


async def test_restore_step_re_adds_a_deleted_step_with_its_connections(
    api: httpx.AsyncClient,
) -> None:
    flow_id = await _create_flow(api, _definition(a="1"))
    await _save(api, flow_id, _without_seed())
    baseline = (await _list(api, flow_id))["items"][-1]

    resp = await api.post(
        f"/api/flows/{flow_id}/drafts/{baseline['id']}/restore-step",
        json={"node_id": "seed"},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    draft = await _draft(api, flow_id)
    assert [n["id"] for n in draft["nodes"]] == ["start", "seed"]
    assert [(c["from_node"], c["to_node"]) for c in draft["connections"]] == [("start", "seed")]
    assert draft["nodes_in_order"] == ["start", "seed"]


async def test_restore_step_of_a_step_the_revision_lacks_is_404(api: httpx.AsyncClient) -> None:
    flow_id = await _create_flow(api, _definition(a="1"))
    await _save(api, flow_id, _definition(a="2"))
    newest = (await _list(api, flow_id))["items"][0]
    resp = await api.post(
        f"/api/flows/{flow_id}/drafts/{newest['id']}/restore-step",
        json={"node_id": "nope"},
        headers=CSRF,
    )
    assert resp.status_code == 404, resp.text


async def test_unknown_or_malformed_revision(api: httpx.AsyncClient) -> None:
    flow_id = await _create_flow(api, _definition(a="1"))
    missing = await api.get(f"/api/flows/{flow_id}/drafts/{uuid.uuid4()}")
    assert missing.status_code == 404, missing.text
    malformed = await api.get(f"/api/flows/{flow_id}/drafts/not-a-uuid")
    assert malformed.status_code == 422, malformed.text


async def test_code_managed_restore_needs_the_override(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow_id = await _create_flow(api, _definition(a="1"))
    await _save(api, flow_id, _definition())
    baseline = (await _list(api, flow_id))["items"][-1]
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE flows SET managed_by = 'code' WHERE id = :id"), {"id": flow_id}
        )

    url = f"/api/flows/{flow_id}/drafts/{baseline['id']}"
    refused = await api.post(f"{url}/restore", json={}, headers=CSRF)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "managed_by_code"
    step = await api.post(f"{url}/restore-step", json={"node_id": "seed"}, headers=CSRF)
    assert step.status_code == 409, step.text

    allowed = await api.post(f"{url}/restore", json={"override_managed": True}, headers=CSRF)
    assert allowed.status_code == 200, allowed.text


async def test_rollback_records_its_source_and_publishes_show_as_markers(
    api: httpx.AsyncClient,
) -> None:
    flow_id = await _create_flow(api, _definition(a="1"))
    assert (await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)).status_code == 200
    await _save(api, flow_id, _definition(a="2"))
    assert (await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)).status_code == 200

    rollback = await api.post(f"/api/flows/{flow_id}/versions/1/rollback", headers=CSRF)
    assert rollback.status_code == 200, rollback.text
    page = await _list(api, flow_id)
    assert page["items"][0]["source"] == "rollback"
    assert {m["version"] for m in page["published"]} >= {1, 2}


async def test_paging_by_cursor(api: httpx.AsyncClient) -> None:
    flow_id = await _create_flow(api, _definition(a="1", b="2", c="3"))
    await _save(api, flow_id, _definition(a="1", b="2"))
    await _save(api, flow_id, _definition(a="1"))
    first = (await api.get(f"/api/flows/{flow_id}/drafts?limit=2")).json()
    assert len(first["items"]) == 2 and first["next_cursor"] is not None
    rest = await api.get(f"/api/flows/{flow_id}/drafts?limit=2&cursor={first['next_cursor']}")
    assert [i["source"] for i in rest.json()["items"]] == ["baseline"]
    assert rest.json()["next_cursor"] is None


# -- The stale-save backstop ---------------------------------


async def _put(
    api: httpx.AsyncClient, flow_id: str, definition: dict[str, Any], **extra: Any
) -> httpx.Response:
    return await api.put(
        f"/api/flows/{flow_id}", json={"definition": definition, **extra}, headers=CSRF
    )


async def test_a_save_from_a_stale_draft_is_refused_and_can_overwrite(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A writer the edit lock can't see — here a push — records a revision;
    the editor's next save names the revision it started from and gets 409
    `stale_draft`, saying who changed it; sending the newest id overwrites."""
    flow_id = await _create_flow(api, _definition(greeting="hello"))
    await _save(api, flow_id, _definition(greeting="one"))
    base = (await api.get(f"/api/flows/{flow_id}")).json()["draft_revision_id"]
    assert base

    # The same person saving on: their checkpoint, so the base still holds.
    kept = await _put(api, flow_id, _definition(greeting="two"), base_revision_id=base)
    assert kept.status_code == 200, kept.text
    assert kept.json()["draft_revision_id"] == base

    # A push lands in between (what `git_sync` records).
    ws = (await api.get("/api/auth/me")).json()["workspace_id"]
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flow_draft_revisions (id, workspace_id, flow_id, definition, source)"
                " VALUES (CAST(:id AS uuid), :ws, :fid, CAST(:d AS jsonb), 'push')"
            ),
            {
                # uuid7, so it sorts after the checkpoint as a real revision would.
                "id": str(uuid7()),
                "ws": ws,
                "fid": flow_id,
                "d": '{"nodes": [], "connections": []}',
            },
        )

    stale = await _put(api, flow_id, _definition(greeting="three"), base_revision_id=base)
    assert stale.status_code == 409, stale.text
    error = stale.json()["error"]
    assert error["code"] == "stale_draft"
    assert error["detail"]["source"] == "push"
    newest = error["detail"]["revision_id"]
    assert newest != base

    # Overwrite: name the newest revision.
    forced = await _put(api, flow_id, _definition(greeting="three"), base_revision_id=newest)
    assert forced.status_code == 200, forced.text
    assert (await _draft(api, flow_id))["nodes"][-1]["params"]["fields"]["greeting"] == "three"

    # No base sent: not checked (a client that doesn't track one).
    assert (await _put(api, flow_id, _definition(greeting="four"))).status_code == 200
    # A base of "no revisions", where there are some, is stale too.
    assert (
        await _put(api, flow_id, _definition(greeting="x"), base_revision_id=None)
    ).status_code == 409
