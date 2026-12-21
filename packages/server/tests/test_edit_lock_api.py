"""The edit lock.

One editor at a time, on the n8n 2.x model. An editor tab holds a flow's lock
under its session id (`X-Tamtree-Edit-Session`) and renews it; another tab's
draft writes are refused with 423 until the lock is released or stale; a stale
lock can be taken over (an admin may take over at any time, audited). Writes
with no session id — push, import, `/v1` — are not this guard's (other tests cover
them)."""

import uuid
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.authz import ROUTE_TABLE, Rule
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from temporalio.client import Client as TemporalClient

CSRF = {"X-Tamtree-Client": "studio"}
TAB_A = "tab-a-" + uuid.uuid4().hex[:8]
TAB_B = "tab-b-" + uuid.uuid4().hex[:8]


def _definition(greeting: str) -> dict[str, Any]:
    return {
        "flow_type": "pipeline",
        "nodes": [
            {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
            {
                "id": "greet",
                "type": "tamtree.set",
                "position": [1.0, 0.0],
                "params": {"fields": {"greeting": greeting}},
            },
        ],
        "connections": [{"from_node": "start", "to_node": "greet"}],
        "nodes_in_order": ["start", "greet"],
    }


def _tab(session: str) -> dict[str, str]:
    return {**CSRF, "X-Tamtree-Edit-Session": session}


class _NoSystem:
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
            temporal_system=cast(TemporalClient, _NoSystem()),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="c2a-test-secret-0123456789abcdef"),
    )


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.fixture
async def owner(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(ws_app) as client:
        registered = await client.post(
            "/api/auth/register",
            json={
                "name": "Alice Owner",
                "email": f"lock-owner-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert registered.status_code == 201, registered.text
        yield client


@pytest.fixture
async def editor(
    ws_app: FastAPI, owner: httpx.AsyncClient, admin_engine: AsyncEngine
) -> AsyncIterator[httpx.AsyncClient]:
    """A second person in the owner's workspace, with the editor role."""
    workspace_id = (await owner.get("/api/auth/me")).json()["workspace_id"]
    email = f"lock-editor-{uuid.uuid4().hex[:10]}@example.com"
    password = "editor pass long enough"
    hasher = PasswordHasher(time_cost=1, memory_cost=8 * 1024, parallelism=1)
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO users (email, password_hash, display_name)"
                    " VALUES (:email, :hash, 'Bob Editor') RETURNING id"
                ),
                {"email": email, "hash": hasher.hash(password)},
            )
        ).one()
        await conn.execute(
            text(
                "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                " VALUES (:ws, :user, 'editor')"
            ),
            {"ws": workspace_id, "user": str(row.id)},
        )
    async with _client(ws_app) as client:
        login = await client.post(
            "/api/auth/login", json={"email": email, "password": password}, headers=CSRF
        )
        assert login.status_code == 200, login.text
        yield client


async def _flow(api: httpx.AsyncClient) -> str:
    created = await api.post(
        "/api/flows",
        json={"name": f"locked {uuid.uuid4().hex[:6]}", "definition": _definition("hi")},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    return cast(str, created.json()["id"])


async def _save(
    api: httpx.AsyncClient, flow_id: str, greeting: str, session: str | None
) -> httpx.Response:
    return await api.put(
        f"/api/flows/{flow_id}",
        json={"definition": _definition(greeting)},
        headers=_tab(session) if session else CSRF,
    )


async def _age_lock(admin_engine: AsyncEngine, flow_id: str, seconds: int) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE flow_edit_locks SET renewed_at = now() - make_interval(secs => :s)"
                " WHERE flow_id = :fid"
            ),
            {"s": seconds, "fid": flow_id},
        )


async def test_one_tab_holds_the_lock_and_another_is_refused(owner: httpx.AsyncClient) -> None:
    flow_id = await _flow(owner)

    held = await owner.post(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_A))
    assert held.status_code == 200, held.text
    assert held.json()["held"] is True
    assert held.json()["holder"]["name"] == "Alice Owner"
    first_acquired = held.json()["acquired_at"]

    # Renewing is idempotent for the holder: same lock, same acquisition time.
    renewed = (await owner.post(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_A))).json()
    assert renewed["held"] is True
    assert renewed["acquired_at"] == first_acquired

    # A second tab — the same person counts as another session — is second.
    second = (await owner.post(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_B))).json()
    assert second["held"] is False
    assert second["holder"]["name"] == "Alice Owner"

    # GET names the holder, and says whether *this* tab holds it.
    as_a = (await owner.get(f"/api/flows/{flow_id}", headers=_tab(TAB_A))).json()["edit_lock"]
    as_b = (await owner.get(f"/api/flows/{flow_id}", headers=_tab(TAB_B))).json()["edit_lock"]
    assert (as_a["held"], as_b["held"]) == (True, False)

    refused = await _save(owner, flow_id, "from tab b", TAB_B)
    assert refused.status_code == 423, refused.text
    assert refused.json()["error"]["code"] == "locked"
    assert refused.json()["error"]["detail"]["locked_by"]["name"] == "Alice Owner"

    assert (await _save(owner, flow_id, "from tab a", TAB_A)).status_code == 200
    # No session id (push, import, /v1): not the lock's write.
    assert (await _save(owner, flow_id, "from a push", None)).status_code == 200


async def test_release_frees_the_lock_and_only_the_holder_can(owner: httpx.AsyncClient) -> None:
    flow_id = await _flow(owner)
    await owner.post(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_A))

    noop = await owner.delete(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_B))
    assert noop.status_code == 204
    still = (await owner.post(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_B))).json()
    assert still["held"] is False

    released = await owner.delete(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_A))
    assert released.status_code == 204
    taken = (await owner.post(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_B))).json()
    assert taken["held"] is True
    assert (await _save(owner, flow_id, "tab a again", TAB_A)).status_code == 423


async def test_a_stale_lock_is_free_and_the_old_holder_is_then_refused(
    owner: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow_id = await _flow(owner)
    await owner.post(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_A))
    await _age_lock(admin_engine, flow_id, 30)
    fresh = (await owner.get(f"/api/flows/{flow_id}")).json()["edit_lock"]
    assert fresh["stale"] is False

    await _age_lock(admin_engine, flow_id, 60)  # two missed renewals and more
    stale = (await owner.get(f"/api/flows/{flow_id}")).json()["edit_lock"]
    assert stale["stale"] is True
    # A stale lock refuses nobody, and the next acquire takes it.
    assert (await _save(owner, flow_id, "while stale", TAB_B)).status_code == 200
    taken = (await owner.post(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_B))).json()
    assert taken["held"] is True
    assert (await _save(owner, flow_id, "tab a is back", TAB_A)).status_code == 423


async def test_take_over_needs_a_stale_lock_or_an_admin_and_is_audited(
    owner: httpx.AsyncClient, editor: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow_id = await _flow(owner)
    await owner.post(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_A))

    # Bob (editor) cannot take a live lock …
    early = await editor.post(f"/api/flows/{flow_id}/edit-lock/take-over", headers=_tab(TAB_B))
    assert early.status_code == 409, early.text
    assert early.json()["error"]["detail"]["locked_by"]["name"] == "Alice Owner"

    # … but can once it is stale, and Alice's tab is then refused.
    await _age_lock(admin_engine, flow_id, 60)
    took = await editor.post(f"/api/flows/{flow_id}/edit-lock/take-over", headers=_tab(TAB_B))
    assert took.status_code == 200, took.text
    assert took.json()["held"] is True
    assert took.json()["holder"]["name"] == "Bob Editor"
    assert (await _save(owner, flow_id, "alice, late", TAB_A)).status_code == 423

    # Alice is an owner: she may take a live lock back at any time.
    back = await owner.post(f"/api/flows/{flow_id}/edit-lock/take-over", headers=_tab(TAB_A))
    assert back.status_code == 200, back.text
    assert (await _save(editor, flow_id, "bob, late", TAB_B)).status_code == 423

    async with admin_engine.begin() as conn:
        actions = (
            await conn.execute(
                text(
                    "SELECT action FROM audit_log WHERE target_id = :fid"
                    " AND action = 'flow.edit_lock_takeover'"
                ),
                {"fid": flow_id},
            )
        ).all()
    assert len(actions) == 2


async def test_a_session_id_is_not_a_password(
    owner: httpx.AsyncClient, editor: httpx.AsyncClient
) -> None:
    """The holder is a (user, session) pair: Bob sending Alice's session id is
    still refused, and cannot renew or release her lock."""
    flow_id = await _flow(owner)
    await owner.post(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_A))
    assert (await _save(editor, flow_id, "spoofed", TAB_A)).status_code == 423
    renew = (await editor.post(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_A))).json()
    assert renew["held"] is False
    await editor.delete(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_A))
    assert (await _save(owner, flow_id, "still alice's", TAB_A)).status_code == 200


async def test_every_studio_draft_writer_takes_the_guard(owner: httpx.AsyncClient) -> None:
    """Restore to draft, the Draft history restores and rollback all rewrite
    the draft, so a tab that doesn't hold the lock can't make them either."""
    flow_id = await _flow(owner)
    published = await owner.post(f"/api/flows/{flow_id}/publish", headers=CSRF)  # v1
    assert published.status_code == 200, published.text
    await _save(owner, flow_id, "v2", None)
    await owner.post(f"/api/flows/{flow_id}/publish", headers=CSRF)  # v2
    await owner.post(f"/api/flows/{flow_id}/edit-lock", headers=_tab(TAB_A))
    revision = (await owner.get(f"/api/flows/{flow_id}/drafts")).json()["items"][-1]["id"]

    for path, body in (
        (f"/api/flows/{flow_id}/versions/1/restore", {}),
        (f"/api/flows/{flow_id}/drafts/{revision}/restore", {}),
        (f"/api/flows/{flow_id}/drafts/{revision}/restore-step", {"node_id": "greet"}),
        (f"/api/flows/{flow_id}/versions/1/rollback", None),
    ):
        refused = await owner.post(path, json=body, headers=_tab(TAB_B))
        assert refused.status_code == 423, f"{path}: {refused.text}"

    assert (
        await owner.post(f"/api/flows/{flow_id}/versions/1/restore", json={}, headers=_tab(TAB_A))
    ).status_code == 200


async def test_the_lock_routes_need_a_session_and_an_editor() -> None:
    assert ROUTE_TABLE[("POST", "/api/flows/{flow_id}/edit-lock")] == Rule("draft:flows")
    assert ROUTE_TABLE[("DELETE", "/api/flows/{flow_id}/edit-lock")] == Rule("draft:flows")
    assert ROUTE_TABLE[("POST", "/api/flows/{flow_id}/edit-lock/take-over")] == Rule("draft:flows")


async def test_acquire_without_a_session_header_is_refused(owner: httpx.AsyncClient) -> None:
    flow_id = await _flow(owner)
    missing = await owner.post(f"/api/flows/{flow_id}/edit-lock", headers=CSRF)
    assert missing.status_code == 422
