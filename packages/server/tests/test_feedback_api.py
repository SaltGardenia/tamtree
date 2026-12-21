"""Feedback API tests — `POST /v1/runs/{id}/feedback` capture, negative
feedback auto-seeding an `eval_cases(source='feedback')` regression, the
`/api/feedback` dashboard listing, and the online-eval config setting.

The feedback routers are not yet mounted by `create_app` (the lead wires them
in `app.py`), so the test app is built by `create_app` and then extended with
`feedback_router` / `feedback_v1_router`. `/v1` operates in
`V1Deps.workspace_id`; to let a POST (v1) and a GET (session) meet in one
workspace, each test pins `app.state.v1.workspace_id` to the session workspace.
"""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.session import AuthDeps
from tamtree_server.evals.feedback_api import (
    feedback_router,
    feedback_runs_router,
    feedback_v1_router,
)
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def ws_app(app_engine: AsyncEngine, object_store: InMemoryObjectStore) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    app = create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=object_store,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p7-test-secret-0123456789abcdef"),
    )
    app.include_router(feedback_router)
    app.include_router(feedback_runs_router)
    app.include_router(feedback_v1_router)
    return app


async def _register(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Feedback Tester",
            "email": f"fb-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client


async def _workspace_id(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> str:
    resp = await api.post(
        "/api/end-users",
        json={"channel": "widget", "external_id": f"v-{uuid.uuid4().hex[:8]}"},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM end_users WHERE id = :id"),
                    {"id": resp.json()["id"]},
                )
            ).scalar_one()
        )


@pytest.fixture
async def setup(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    client = await _register(ws_app)
    ws = await _workspace_id(client, admin_engine)
    # Pin the /v1 workspace to the session's so v1 POST + api GET meet.
    ws_app.state.v1.workspace_id = ws
    # /v1 requires a Bearer key on an auth-enabled app. The
    # session cookie still drives the /api half; nothing there reads this.
    minted = await client.post(
        "/api/keys", json={"name": "feedback-tests"}, headers={"X-Tamtree-Client": "studio"}
    )
    assert minted.status_code == 201, minted.text
    client.headers["Authorization"] = f"Bearer {minted.json()['key']}"
    yield client, ws
    await client.aclose()


async def _seed_run(
    admin_engine: AsyncEngine,
    workspace_id: str,
    *,
    flow_id: str | None = None,
    input_ref: str | None = None,
    end_user_id: str | None = None,
) -> str:
    flow_id = flow_id or str(uuid7())
    run_id = str(uuid7())
    conversation_id: str | None = None
    async with admin_engine.begin() as conn:
        exists = (
            await conn.execute(text("SELECT 1 FROM flows WHERE id = :id"), {"id": flow_id})
        ).first()
        if exists is None:
            await conn.execute(
                text(
                    "INSERT INTO flows (id, workspace_id, name, flow_type)"
                    " VALUES (:id, :ws, :name, 'pipeline')"
                ),
                {"id": flow_id, "ws": workspace_id, "name": f"fb-flow-{flow_id[-12:]}"},
            )
        if end_user_id is not None:
            conversation_id = str(uuid7())
            await conn.execute(
                text(
                    "INSERT INTO conversations (id, workspace_id, flow_id, end_user_id)"
                    " VALUES (:id, :ws, :flow, :eu)"
                ),
                {"id": conversation_id, "ws": workspace_id, "flow": flow_id, "eu": end_user_id},
            )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, conversation_id, status,"
                " trigger_type, input_ref)"
                " VALUES (:id, :ws, :flow, :conv, 'succeeded', 'api', :input_ref)"
            ),
            {
                "id": run_id,
                "ws": workspace_id,
                "flow": flow_id,
                "conv": conversation_id,
                "input_ref": input_ref,
            },
        )
    return run_id


async def _make_end_user(api: httpx.AsyncClient) -> str:
    resp = await api.post(
        "/api/end-users",
        json={"channel": "widget", "external_id": f"e-{uuid.uuid4().hex[:8]}"},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def test_post_feedback_round_trips(
    setup: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    api, ws = setup
    end_user = await _make_end_user(api)
    run_id = await _seed_run(admin_engine, ws, end_user_id=end_user)

    resp = await api.post(
        f"/v1/runs/{run_id}/feedback", json={"rating": 5, "comment": "great answer"}
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["run_id"] == run_id
    assert body["rating"] == 5
    assert body["comment"] == "great answer"
    assert body["seeded_case_id"] is None

    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text("SELECT rating, comment, end_user_id FROM feedback WHERE id = :id"),
                {"id": body["id"]},
            )
        ).first()
    assert row is not None
    assert row.rating == 5
    assert row.comment == "great answer"
    assert str(row.end_user_id) == end_user


async def test_post_feedback_unknown_run_404(setup: tuple[httpx.AsyncClient, str]) -> None:
    api, _ws = setup
    resp = await api.post(f"/v1/runs/{uuid7()}/feedback", json={"rating": 4})
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"


async def test_rating_bounds_rejected(
    setup: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    api, ws = setup
    run_id = await _seed_run(admin_engine, ws)
    assert (await api.post(f"/v1/runs/{run_id}/feedback", json={"rating": 0})).status_code == 422
    assert (await api.post(f"/v1/runs/{run_id}/feedback", json={"rating": 6})).status_code == 422


async def test_negative_feedback_seeds_case(
    setup: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> None:
    api, ws = setup
    input_ref = f"ws/{ws}/runs/input-{uuid.uuid4().hex[:8]}.json"
    await object_store.put_json(input_ref, {"main": [{"json": {"message": "hi"}}]})
    run_id = await _seed_run(admin_engine, ws, input_ref=input_ref)

    resp = await api.post(
        f"/v1/runs/{run_id}/feedback",
        json={"rating": 2, "comment": "did not answer my question"},
    )
    assert resp.status_code == 201, resp.text
    case_id = resp.json()["seeded_case_id"]
    assert case_id is not None

    async with admin_engine.begin() as conn:
        suite = (
            await conn.execute(
                text("SELECT id, description FROM eval_suites WHERE workspace_id = :ws"),
                {"ws": ws},
            )
        ).first()
        assert suite is not None
        case = (
            await conn.execute(
                text(
                    "SELECT suite_id, source, source_run_id, input, assertions"
                    " FROM eval_cases WHERE id = :id"
                ),
                {"id": case_id},
            )
        ).first()
    assert case is not None
    assert str(case.suite_id) == str(suite.id)
    assert case.source == "feedback"
    assert str(case.source_run_id) == run_id
    assert case.input == {"message": "hi"}
    rubric = case.assertions[0]["rubric"]
    assert "did not answer my question" in rubric

    # The suite is the shared "User feedback" one.
    listed = await api.get("/api/eval-suites")
    names = [s["name"] for s in listed.json()["items"]]
    assert "User feedback" in names


async def test_second_negative_feedback_no_duplicate_case(
    setup: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> None:
    api, ws = setup
    input_ref = f"ws/{ws}/runs/input-{uuid.uuid4().hex[:8]}.json"
    await object_store.put_json(input_ref, {"main": [{"json": {"message": "hi"}}]})
    run_id = await _seed_run(admin_engine, ws, input_ref=input_ref)

    first = await api.post(f"/v1/runs/{run_id}/feedback", json={"rating": 1, "comment": "bad"})
    assert first.status_code == 201
    assert first.json()["seeded_case_id"] is not None

    second = await api.post(f"/v1/runs/{run_id}/feedback", json={"rating": 2, "comment": "still"})
    assert second.status_code == 201
    assert second.json()["seeded_case_id"] is None

    async with admin_engine.begin() as conn:
        count = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM eval_cases"
                    " WHERE source = 'feedback' AND source_run_id = :run_id"
                ),
                {"run_id": run_id},
            )
        ).scalar_one()
    assert count == 1


async def test_positive_feedback_seeds_nothing(
    setup: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> None:
    api, ws = setup
    input_ref = f"ws/{ws}/runs/input-{uuid.uuid4().hex[:8]}.json"
    await object_store.put_json(input_ref, {"main": [{"json": {"message": "hi"}}]})
    run_id = await _seed_run(admin_engine, ws, input_ref=input_ref)

    resp = await api.post(f"/v1/runs/{run_id}/feedback", json={"rating": 4})
    assert resp.status_code == 201
    assert resp.json()["seeded_case_id"] is None

    async with admin_engine.begin() as conn:
        count = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM eval_cases"
                    " WHERE source = 'feedback' AND workspace_id = :ws"
                ),
                {"ws": ws},
            )
        ).scalar_one()
    assert count == 0


async def test_list_feedback_newest_first_and_flow_filter(
    setup: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    api, ws = setup
    flow_a = str(uuid7())
    flow_b = str(uuid7())
    run_a1 = await _seed_run(admin_engine, ws, flow_id=flow_a)
    run_a2 = await _seed_run(admin_engine, ws, flow_id=flow_a)
    run_b = await _seed_run(admin_engine, ws, flow_id=flow_b)

    assert (await api.post(f"/v1/runs/{run_a1}/feedback", json={"rating": 3})).status_code == 201
    assert (await api.post(f"/v1/runs/{run_a2}/feedback", json={"rating": 4})).status_code == 201
    assert (await api.post(f"/v1/runs/{run_b}/feedback", json={"rating": 5})).status_code == 201

    listed = await api.get("/api/feedback")
    assert listed.status_code == 200
    items = listed.json()["items"]
    # Newest first: run_b, run_a2, run_a1.
    assert [i["run_id"] for i in items] == [run_b, run_a2, run_a1]

    filtered = await api.get("/api/feedback", params={"flow_id": flow_a})
    run_ids = {i["run_id"] for i in filtered.json()["items"]}
    assert run_ids == {run_a1, run_a2}
    assert all(i["flow_id"] == flow_a for i in filtered.json()["items"])


async def test_online_config_get_defaults_and_round_trip(
    setup: tuple[httpx.AsyncClient, str],
) -> None:
    api, _ws = setup
    initial = await api.get("/api/eval-suites/online-config")
    assert initial.status_code == 200
    assert initial.json() == {"sample_pct": 0.0, "drift_delta": 0.1}

    ok = await api.put(
        "/api/eval-suites/online-config",
        json={"sample_pct": 25, "drift_delta": 0.2},
        headers=CSRF,
    )
    assert ok.status_code == 200
    assert ok.json() == {"sample_pct": 25.0, "drift_delta": 0.2}

    roundtrip = await api.get("/api/eval-suites/online-config")
    assert roundtrip.json() == {"sample_pct": 25.0, "drift_delta": 0.2}

    bad = await api.put(
        "/api/eval-suites/online-config",
        json={"sample_pct": 150, "drift_delta": 0.2},
        headers=CSRF,
    )
    assert bad.status_code == 422


# -- A builder's thumb on a turn -------------------


async def test_studio_feedback_is_marked_authored_and_never_seeds(
    setup: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> None:
    api, ws = setup
    input_ref = f"ws/{ws}/runs/input-{uuid.uuid4().hex[:8]}.json"
    await object_store.put_json(input_ref, {"main": [{"json": {"message": "hi"}}]})
    run_id = await _seed_run(admin_engine, ws, input_ref=input_ref)

    down = await api.post(
        f"/api/runs/{run_id}/feedback",
        json={"rating": 1, "comment": "picked the wrong member"},
        headers=CSRF,
    )
    assert down.status_code == 201, down.text
    body = down.json()
    assert body["source"] == "studio"
    assert body["author_user_id"] is not None
    # P2-a: a builder's thumb down is a signal, not a case.
    assert body["seeded_case_id"] is None
    async with admin_engine.begin() as conn:
        cases = (
            await conn.execute(
                text("SELECT count(*) FROM eval_cases WHERE source_run_id = :id"), {"id": run_id}
            )
        ).scalar_one()
        row = (
            await conn.execute(
                text("SELECT end_user_id, author_user_id FROM feedback WHERE id = :id"),
                {"id": body["id"]},
            )
        ).one()
    assert cases == 0
    assert row.end_user_id is None
    assert str(row.author_user_id) == body["author_user_id"]

    # Changing the thumb appends; the run's list is newest first.
    up = await api.post(f"/api/runs/{run_id}/feedback", json={"rating": 5}, headers=CSRF)
    assert up.status_code == 201, up.text
    assert (await api.post(f"/v1/runs/{run_id}/feedback", json={"rating": 4})).status_code == 201
    listed = (await api.get(f"/api/runs/{run_id}/feedback")).json()["items"]
    assert [(i["source"], i["rating"]) for i in listed] == [
        ("end_user", 4),
        ("studio", 5),
        ("studio", 1),
    ]

    # The Feedback page can leave a builder's ratings out.
    end_users = (await api.get("/api/feedback", params={"source": "end_user"})).json()["items"]
    assert [i["rating"] for i in end_users] == [4]
    assert end_users[0]["author_user_id"] is None


async def test_studio_feedback_unknown_run_404(setup: tuple[httpx.AsyncClient, str]) -> None:
    api, _ws = setup
    resp = await api.post(f"/api/runs/{uuid7()}/feedback", json={"rating": 5}, headers=CSRF)
    assert resp.status_code == 404
