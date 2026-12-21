"""Engine API accept suite: the `/v1` surface an app built on Tamtree reads.

Batch A — a run's usage rollup, trigger and output pointer on `RunOut`,
its assembled output, its persisted trace and the workspace's
month-to-date spend. Batch B — a run started with the caller's metadata
and end user, and the run list filtered by them. Batch D — the files
a run saved, listed and downloaded. Each route is driven
with a real minted API key, so scope enforcement and key-resolved tenancy are
the production path, not a bootstrap shortcut:

* happy path over a seeded terminal run;
* wrong scope → 403 `forbidden`;
* another workspace's run → 404, never 403 (existence is not disclosed);
* cursor paging;
* and, for events, that no captured-prompt pointer is reachable from `/v1`.

Runs are seeded straight into Postgres: what is under test is the read
surface, and the rollup that fills it is `record_run_status`'s — a real run
proving the two meet is in `test_api_v1.py`.
"""

import json
import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import TQ_DEFAULT, WorkspaceObjectStore
from tamtree_engine.assets import create_asset
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from temporalio.client import Client as TemporalClient

from .test_api_keys import CSRF, _mint
from .test_api_v1 import FLOW_DEFINITION

OUTPUT = {"main": [{"json": {"sentiment": "positive"}, "binary": None}]}


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


class _NoopTemporal:
    """Accepts a start and runs nothing: This is about what admission stores.
    With no event stream wired, `POST …/run` answers 202 at once."""

    async def start_workflow(self, *args: Any, **kwargs: Any) -> None:
        return None


@pytest.fixture
def ws_app(app_engine: AsyncEngine, object_store: InMemoryObjectStore) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),  # decoy: the key decides
            object_store=object_store,
            temporal=cast(TemporalClient, _NoopTemporal()),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="app-surface-secret-0123456789abc"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "App Owner",
            "email": f"app-owner-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client, str(register.json()["workspace_id"])


@pytest.fixture
async def v1(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=ws_app), base_url="http://test"
    ) as client:
        yield client


@pytest.fixture
async def tenant(ws_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    studio, workspace_id = await _register(ws_app)
    try:
        yield studio, workspace_id
    finally:
        await studio.aclose()


async def _headers(studio: httpx.AsyncClient, *scopes: str) -> dict[str, str]:
    minted = await _mint(studio, scopes=list(scopes))
    return {"Authorization": f"Bearer {minted['key']}"}


async def _seed_run(
    engine: AsyncEngine,
    workspace_id: str,
    *,
    output_ref: str | None = None,
    events: Sequence[tuple[str, dict[str, Any]]] = (),
) -> str:
    """A terminal run with a usage rollup, optionally an output pointer and a
    persisted trace (seq 1..n in the order given)."""
    flow_id, run_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                " draft_definition)"
                " VALUES (:id, :ws, :name, 'pipeline', :tq, CAST(:definition AS jsonb))"
            ),
            {
                "id": flow_id,
                "ws": workspace_id,
                "name": f"surface-{flow_id[:8]}",
                "tq": TQ_DEFAULT,
                "definition": json.dumps(FLOW_DEFINITION),
            },
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                " trigger_type, tokens_in, tokens_out, total_cost_usd, output_ref,"
                " started_at, completed_at)"
                " VALUES (:id, :ws, :flow, 1, 'succeeded', 'webhook', 4210, 880, 0.0231,"
                " :output_ref, now(), now())"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id, "output_ref": output_ref},
        )
        for seq, (event, payload) in enumerate(events, start=1):
            await conn.execute(
                text(
                    "INSERT INTO run_events (workspace_id, run_id, seq, event, payload)"
                    " VALUES (:ws, :run_id, :seq, :event, CAST(:payload AS jsonb))"
                ),
                {
                    "ws": workspace_id,
                    "run_id": run_id,
                    "seq": seq,
                    "event": event,
                    "payload": json.dumps({"event": event, **payload}),
                },
            )
    return run_id


# -- RunOut widened --------------------------------------------------------


async def test_run_reports_usage_trigger_and_output_pointer(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    studio, workspace_id = tenant
    ref = f"ws/{workspace_id}/run/x/out.json"
    run_id = await _seed_run(admin_engine, workspace_id, output_ref=ref)
    headers = await _headers(studio, "read:runs")

    run = await v1.get(f"/v1/runs/{run_id}", headers=headers)
    assert run.status_code == 200, run.text
    body = run.json()
    assert body["tokens_in"] == 4210
    assert body["tokens_out"] == 880
    assert body["total_cost_usd"] == pytest.approx(0.0231)
    assert body["trigger_type"] == "webhook"
    assert body["output_ref"] == ref
    # Widened, not widened into studio internals.
    assert not {"trust_status", "trace_id", "error_details"} & body.keys()

    # The list serializes through the same `_run_out`.
    listed = await v1.get("/v1/runs", headers=headers)
    assert listed.status_code == 200, listed.text
    (item,) = [r for r in listed.json()["items"] if r["id"] == run_id]
    assert item["tokens_in"] == 4210 and item["trigger_type"] == "webhook"

    # The studio reads the same numbers off the same row.
    studio_run = await studio.get(f"/api/runs/{run_id}", headers=CSRF)
    assert studio_run.status_code == 200, studio_run.text
    for field in ("tokens_in", "tokens_out", "total_cost_usd", "trigger_type", "output_ref"):
        assert studio_run.json()[field] == body[field], field


# -- GET /v1/runs/{id}/output ---------------------------------------------


async def test_output_returns_the_assembled_ports(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> None:
    studio, workspace_id = tenant
    ref = f"ws/{workspace_id}/run/out.json"
    await object_store.put_json(ref, OUTPUT)
    run_id = await _seed_run(admin_engine, workspace_id, output_ref=ref)
    headers = await _headers(studio, "read:runs")

    response = await v1.get(f"/v1/runs/{run_id}/output", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"output_ref": ref, "ports": OUTPUT}

    # Lifted, not duplicated: the studio route answers identically.
    studio_output = await studio.get(f"/api/runs/{run_id}/output", headers=CSRF)
    assert studio_output.json() == response.json()


async def test_a_run_with_no_output_is_empty_not_missing(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    studio, workspace_id = tenant
    run_id = await _seed_run(admin_engine, workspace_id)
    headers = await _headers(studio, "read:runs")

    response = await v1.get(f"/v1/runs/{run_id}/output", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"output_ref": None, "ports": {}}


# -- GET /v1/runs/{id}/events ---------------------------------------------


_TRACE: list[tuple[str, dict[str, Any]]] = [
    ("step_start", {"node_id": "start"}),
    ("llm_call", {"model": "m", "provider": "p", "payload_ref": "ws/secret/prompt.json"}),
    ("awaiting_human", {"kind": "approval", "prompt": "Refund 240?", "node_id": "gate"}),
    ("step_complete", {"node_id": "gate"}),
    ("run_complete", {"status": "succeeded"}),
]


async def test_events_replay_the_trace_in_seq_order(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    studio, workspace_id = tenant
    run_id = await _seed_run(admin_engine, workspace_id, events=_TRACE)
    headers = await _headers(studio, "read:runs")

    response = await v1.get(f"/v1/runs/{run_id}/events", headers=headers)
    assert response.status_code == 200, response.text
    page = response.json()
    assert [item["seq"] for item in page["items"]] == [1, 2, 3, 4, 5]
    assert [item["event"] for item in page["items"]] == [event for event, _ in _TRACE]
    assert page["next_cursor"] is None

    parked = await v1.get(
        f"/v1/runs/{run_id}/events", params={"types": "awaiting_human"}, headers=headers
    )
    (gate,) = parked.json()["items"]
    assert gate["seq"] == 3
    assert gate["payload"]["prompt"] == "Refund 240?"


async def test_events_never_expose_a_captured_payload_pointer(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    studio, workspace_id = tenant
    run_id = await _seed_run(admin_engine, workspace_id, events=_TRACE)
    headers = await _headers(studio, "read:runs")

    response = await v1.get(f"/v1/runs/{run_id}/events", headers=headers)
    assert response.status_code == 200, response.text
    assert "payload_ref" not in response.text
    (llm,) = [item for item in response.json()["items"] if item["event"] == "llm_call"]
    assert llm["payload"]["model"] == "m"

    # The studio's own trace keeps the pointer its payload route resolves.
    studio_events = await studio.get(f"/api/runs/{run_id}/events", headers=CSRF)
    assert "payload_ref" in studio_events.text
    # …and that route has no `/v1` twin.
    twin = await v1.get(f"/v1/runs/{run_id}/events/2/payload", headers=headers)
    assert twin.status_code == 404, twin.text


async def test_events_never_expose_what_capture_adds_to_tool_rows(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    """Conversation debugging: a tool call's arguments follow the prompt
    rule, and a whole result's key is another object key `/v1` cannot resolve."""
    studio, workspace_id = tenant
    trace: list[tuple[str, dict[str, Any]]] = [
        ("act", {"act_type": "tool", "target": "lookup", "arguments": '{"q": "secret"}'}),
        ("observe", {"summary": "ok", "result_ref": "ws/secret/tools/0-c.json"}),
    ]
    run_id = await _seed_run(admin_engine, workspace_id, events=trace)
    headers = await _headers(studio, "read:runs")

    response = await v1.get(f"/v1/runs/{run_id}/events", headers=headers)
    assert response.status_code == 200, response.text
    assert "arguments" not in response.text
    assert "result_ref" not in response.text
    act = next(item for item in response.json()["items"] if item["event"] == "act")
    assert act["payload"]["target"] == "lookup"


async def test_events_page_by_cursor(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    studio, workspace_id = tenant
    run_id = await _seed_run(admin_engine, workspace_id, events=_TRACE)
    headers = await _headers(studio, "read:runs")

    seen: list[int] = []
    cursor: str | None = None
    for _ in range(10):
        params: dict[str, Any] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        page = (await v1.get(f"/v1/runs/{run_id}/events", params=params, headers=headers)).json()
        seen.extend(item["seq"] for item in page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [1, 2, 3, 4, 5]

    # `after_seq` is the same cursor, spelled as a number.
    tail = await v1.get(f"/v1/runs/{run_id}/events", params={"after_seq": 3}, headers=headers)
    assert [item["seq"] for item in tail.json()["items"]] == [4, 5]

    bad = await v1.get(f"/v1/runs/{run_id}/events", params={"cursor": "x"}, headers=headers)
    assert bad.status_code == 422, bad.text
    assert bad.json()["error"]["code"] == "validation_error"


# -- scope + tenancy, every batch-A route --------------------------------------


_READS = ("/v1/runs/{id}", "/v1/runs/{id}/output", "/v1/runs/{id}/events")


async def test_wrong_scope_is_forbidden(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    studio, workspace_id = tenant
    run_id = await _seed_run(admin_engine, workspace_id, events=_TRACE)
    headers = await _headers(studio, "write:flows")
    for route in _READS:
        response = await v1.get(route.format(id=run_id), headers=headers)
        assert response.status_code == 403, f"{route}: {response.text}"
        assert response.json()["error"]["code"] == "forbidden"
    # Stopping a run is `run:flow`; reading one does not grant it.
    cancel = await v1.post(f"/v1/runs/{run_id}/cancel", headers=await _headers(studio, "read:runs"))
    assert cancel.status_code == 403, cancel.text


async def test_another_workspaces_run_is_not_found(
    ws_app: FastAPI,
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> None:
    studio, _ = tenant
    other_studio, other_workspace = await _register(ws_app)
    await other_studio.aclose()
    ref = f"ws/{other_workspace}/run/out.json"
    await object_store.put_json(ref, OUTPUT)
    foreign = await _seed_run(admin_engine, other_workspace, output_ref=ref, events=_TRACE)

    headers = await _headers(studio, "read:runs")
    for route in _READS:
        response = await v1.get(route.format(id=foreign), headers=headers)
        assert response.status_code == 404, f"{route}: {response.text}"
        assert response.json()["error"]["code"] == "not_found"


# -- Month-to-date spend -----------------------------------------------------


async def _seed_spend(engine: AsyncEngine, workspace_id: str) -> None:
    """One row in each cost band: an invoice, an estimate, and a call nothing
    could price."""
    rows = [
        (1000, 200, "0.0120", "billed"),
        (500, 100, "0.0040", "catalog"),
        (300, 50, "0", "unpriced"),
    ]
    async with engine.begin() as conn:
        for tokens_in, tokens_out, cost_usd, cost_source in rows:
            await conn.execute(
                text(
                    "INSERT INTO usage_ledger (workspace_id, node_id, tokens_in, tokens_out,"
                    " cost_usd, cost_source)"
                    " VALUES (:ws, 'node-1', :tin, :tout, CAST(:cost AS numeric), :source)"
                ),
                {
                    "ws": workspace_id,
                    "tin": tokens_in,
                    "tout": tokens_out,
                    "cost": cost_usd,
                    "source": cost_source,
                },
            )


async def test_usage_summary_matches_the_studio_rollup(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    studio, workspace_id = tenant
    await _seed_spend(admin_engine, workspace_id)
    budget = await studio.put(
        "/api/budgets", json={"monthly_limit_usd": "200", "enabled": True}, headers=CSRF
    )
    assert budget.status_code == 200, budget.text

    response = await v1.get("/v1/usage/summary", headers=await _headers(studio, "read:usage"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == (await studio.get("/api/usage/summary")).json()
    # The three bands survive onto /v1 intact — an invoice, an estimate, and
    # an admission of ignorance, never collapsed into the one figure.
    assert (body["tokens_in"], body["tokens_out"]) == (1800, 350)
    assert float(body["cost_exact"]) == pytest.approx(0.012)
    assert float(body["cost_estimated"]) == pytest.approx(0.004)
    assert float(body["cost_usd"]) == pytest.approx(0.016)
    assert body["unpriced_calls"] == 1
    assert float(body["budget"]["monthly_limit_usd"]) == 200.0


async def test_usage_summary_is_opt_in(
    v1: httpx.AsyncClient, tenant: tuple[httpx.AsyncClient, str]
) -> None:
    """A key minted with the default scopes cannot read spend: `read:usage` is
    never a default."""
    studio, _ = tenant
    minted = await _mint(studio)
    assert "read:usage" not in minted["scopes"]
    response = await v1.get(
        "/v1/usage/summary", headers={"Authorization": f"Bearer {minted['key']}"}
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "forbidden"


# -- A run started with the caller's metadata and end user -------------------


async def _seed_published_flow(engine: AsyncEngine, workspace_id: str) -> str:
    flow_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                " draft_definition)"
                " VALUES (:id, :ws, :name, 'pipeline', :tq, CAST(:definition AS jsonb))"
            ),
            {
                "id": flow_id,
                "ws": workspace_id,
                "name": f"published-{flow_id[:8]}",
                "tq": TQ_DEFAULT,
                "definition": json.dumps(FLOW_DEFINITION),
            },
        )
        await conn.execute(
            text(
                "INSERT INTO flow_versions (id, workspace_id, flow_id, version, definition)"
                " VALUES (:vid, :ws, :fid, 1, CAST(:definition AS jsonb))"
            ),
            {
                "vid": version_id,
                "ws": workspace_id,
                "fid": flow_id,
                "definition": json.dumps(FLOW_DEFINITION),
            },
        )
        await conn.execute(
            text("UPDATE flows SET active_version_id = :vid WHERE id = :fid"),
            {"vid": version_id, "fid": flow_id},
        )
    return flow_id


async def test_a_run_carries_its_metadata_and_end_user(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    studio, workspace_id = tenant
    flow_id = await _seed_published_flow(admin_engine, workspace_id)
    headers = await _headers(studio, "run:flow", "read:runs")
    body = {
        "input": {"place_id": "ChIJ"},
        "metadata": {"customer_id": "c_42", "ticket": "T-118"},
        "end_user_ref": "portal-user-9f3",
    }

    started = await v1.post(f"/v1/flows/{flow_id}/run", json=body, headers=headers)
    assert started.status_code == 202, started.text
    run = (await v1.get(f"/v1/runs/{started.json()['run']['id']}", headers=headers)).json()
    assert run["metadata"] == {"customer_id": "c_42", "ticket": "T-118"}
    assert run["end_user_id"]

    # The same ref resolves to the same person, not a second identity.
    again = await v1.post(f"/v1/flows/{flow_id}/run", json=body, headers=headers)
    assert again.json()["run"]["end_user_id"] == run["end_user_id"]
    async with admin_engine.begin() as conn:
        channel = (
            await conn.execute(
                text(
                    "SELECT channel FROM end_user_identities"
                    " WHERE end_user_id = :id AND external_id = 'portal-user-9f3'"
                ),
                {"id": run["end_user_id"]},
            )
        ).scalar_one()
    assert channel == "api"

    # A run started without either stays uncorrelated.
    bare = await v1.post(f"/v1/flows/{flow_id}/run", headers=headers)
    assert (bare.json()["run"]["metadata"], bare.json()["run"]["end_user_id"]) == (None, None)


@pytest.mark.parametrize(
    ("body", "names"),
    [
        ({"metadata": {f"k{i}": "v" for i in range(33)}}, "32 keys"),
        ({"metadata": {"k": "x" * 513}}, "512 characters"),
        ({"metadata": {f"k{i}": "x" * 400 for i in range(12)}}, "4096"),
        ({"metadata": {"n": 42}}, "string"),
        ({"end_user_ref": ""}, "end_user_ref"),
        ({"place_id": "ChIJ"}, "place_id"),  # unwrapped payload: still refused
    ],
)
async def test_a_run_body_outside_the_caps_is_refused(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    body: dict[str, Any],
    names: str,
) -> None:
    studio, workspace_id = tenant
    flow_id = await _seed_published_flow(admin_engine, workspace_id)
    response = await v1.post(
        f"/v1/flows/{flow_id}/run", json=body, headers=await _headers(studio, "run:flow")
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "validation_error"
    assert names in response.text


# -- Filters on GET /v1/runs ---------------------------------------------------


async def _seed_listed_run(
    engine: AsyncEngine,
    workspace_id: str,
    flow_id: str,
    *,
    status: str = "succeeded",
    created_at: datetime | None = None,
    metadata: dict[str, str] | None = None,
    end_user_id: str | None = None,
) -> str:
    # uuid7, as admission mints them: the list pages on id order, and a uuid4
    # "late" run could sort before the cursor and be skipped.
    run_id = str(uuid7())
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                " trigger_type, created_at, metadata, end_user_id)"
                " VALUES (:id, :ws, :flow, 1, CAST(:status AS run_status), 'api',"
                " :created_at, CAST(:metadata AS jsonb), :end_user_id)"
            ),
            {
                "id": run_id,
                "ws": workspace_id,
                "flow": flow_id,
                "status": status,
                "created_at": created_at or datetime.now(UTC),
                "metadata": json.dumps(metadata) if metadata is not None else None,
                "end_user_id": end_user_id,
            },
        )
    return run_id


async def _seed_end_user(engine: AsyncEngine, workspace_id: str, ref: str) -> str:
    end_user_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO end_users (id, workspace_id) VALUES (:id, :ws)"),
            {"id": end_user_id, "ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO end_user_identities (workspace_id, end_user_id, channel,"
                " external_id) VALUES (:ws, :eu, 'api', :ref)"
            ),
            {"ws": workspace_id, "eu": end_user_id, "ref": ref},
        )
    return end_user_id


async def _ids(v1: httpx.AsyncClient, headers: dict[str, str], query: str) -> set[str]:
    response = await v1.get(f"/v1/runs?{query}", headers=headers)
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["items"]}


async def test_each_filter_narrows_and_they_compose(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    studio, workspace_id = tenant
    flow_a = await _seed_published_flow(admin_engine, workspace_id)
    flow_b = await _seed_published_flow(admin_engine, workspace_id)
    ada = await _seed_end_user(admin_engine, workspace_id, "ada")
    old = datetime(2026, 1, 15, tzinfo=UTC)
    a_old = await _seed_listed_run(
        admin_engine, workspace_id, flow_a, created_at=old, metadata={"customer_id": "c_1"}
    )
    a_failed = await _seed_listed_run(
        admin_engine,
        workspace_id,
        flow_a,
        status="failed",
        metadata={"customer_id": "c_2", "tier": "gold"},
        end_user_id=ada,
    )
    b_parked = await _seed_listed_run(
        admin_engine,
        workspace_id,
        flow_b,
        status="awaiting_human",
        metadata={"customer_id": "c_2"},
    )
    headers = await _headers(studio, "read:runs")

    assert await _ids(v1, headers, f"flow_id={flow_a}") == {a_old, a_failed}
    assert await _ids(v1, headers, "status=failed&status=awaiting_human") == {a_failed, b_parked}
    assert await _ids(v1, headers, "status=failed,awaiting_human") == {a_failed, b_parked}
    assert await _ids(v1, headers, "until=2026-02-01T00:00:00Z") == {a_old}
    assert a_old not in await _ids(v1, headers, "since=2026-02-01")  # no offset: UTC
    assert await _ids(v1, headers, "metadata.customer_id=c_2") == {a_failed, b_parked}
    assert await _ids(v1, headers, "metadata.customer_id=c_2&metadata.tier=gold") == {a_failed}
    assert await _ids(v1, headers, f"end_user_id={ada}") == {a_failed}
    assert await _ids(v1, headers, "end_user_ref=ada") == {a_failed}
    assert await _ids(v1, headers, "end_user_ref=never-seen") == set()
    assert await _ids(v1, headers, f"flow_id={flow_b}&metadata.customer_id=c_2") == {b_parked}
    assert await _ids(v1, headers, f"flow_id={flow_b}&status=failed") == set()


@pytest.mark.parametrize(
    "query",
    [
        "status=finished",
        "end_user_id=not-a-uuid",
        "end_user_id=00000000-0000-0000-0000-000000000001&end_user_ref=ada",
        "metadata.=x",
        "metadata.k=a&metadata.k=b",
        "flow_id=nope",
    ],
)
async def test_a_bad_filter_is_a_422_not_an_unfiltered_list(
    v1: httpx.AsyncClient, tenant: tuple[httpx.AsyncClient, str], query: str
) -> None:
    studio, _ = tenant
    response = await v1.get(f"/v1/runs?{query}", headers=await _headers(studio, "read:runs"))
    assert response.status_code == 422, response.text


async def test_paging_is_stable_across_a_concurrent_insert(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    studio, workspace_id = tenant
    flow_id = await _seed_published_flow(admin_engine, workspace_id)
    seeded = [
        await _seed_listed_run(admin_engine, workspace_id, flow_id, metadata={"batch": "p"})
        for _ in range(4)
    ]
    headers = await _headers(studio, "read:runs")
    first = (await v1.get("/v1/runs?metadata.batch=p&limit=2", headers=headers)).json()
    late = await _seed_listed_run(admin_engine, workspace_id, flow_id, metadata={"batch": "p"})

    seen = [item["id"] for item in first["items"]]
    cursor = first["next_cursor"]
    while cursor:
        page = (
            await v1.get(f"/v1/runs?metadata.batch=p&limit=2&cursor={cursor}", headers=headers)
        ).json()
        seen += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]
    assert len(seen) == len(set(seen))  # nothing twice
    assert set(seen) == {*seeded, late}  # nothing skipped; the late run lands at the end


async def test_the_metadata_filter_is_served_by_the_gin_index(
    tenant: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """The plan, not just the result: `metadata @> …` must be a probe the
    `jsonb_path_ops` index can answer. Seq scans are switched off so a tiny
    test table cannot hide a predicate the index could never serve."""
    _, workspace_id = tenant
    flow_id = await _seed_published_flow(admin_engine, workspace_id)
    await _seed_listed_run(admin_engine, workspace_id, flow_id, metadata={"customer_id": "c_9"})
    async with admin_engine.begin() as conn:
        await conn.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(
            (
                await conn.execute(
                    text(
                        "EXPLAIN SELECT id FROM runs"
                        " WHERE runs.metadata @> CAST(:metadata AS jsonb)"
                    ),
                    {"metadata": json.dumps({"customer_id": "c_9"})},
                )
            ).scalars()
        )
    assert "runs_metadata_gin_idx" in plan, plan


async def test_the_end_user_merge_is_served_by_the_end_user_index(
    admin_engine: AsyncEngine,
) -> None:
    """Deleting an end user (a merge, a privacy erasure) cascades
    `ON DELETE SET NULL` over `end_user_id = $1` with no workspace, since a
    referential check bypasses RLS. The index must lead on `end_user_id`, or
    every such delete reads all of `runs`."""
    async with admin_engine.begin() as conn:
        await conn.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(
            (
                await conn.execute(
                    text("EXPLAIN SELECT id FROM runs WHERE end_user_id = CAST(:id AS uuid)"),
                    {"id": str(uuid.uuid4())},
                )
            ).scalars()
        )
    assert "runs_end_user_id_idx" in plan, plan


# -- The files a run saved ---------------------------------------------------


async def _seed_asset(
    engine: AsyncEngine,
    object_store: InMemoryObjectStore,
    workspace_id: str,
    *,
    saved_by: Sequence[str],
    name: str = "business-review.pdf",
    data: bytes = b"%PDF-1.7 review",
    mime_type: str = "application/pdf",
) -> str:
    """An asset in the library, linked to each run in `saved_by` the way
    `DbAssetStore.save` links it. `saved_by=()` is an uploaded asset."""
    async with engine.begin() as conn:
        record = await create_asset(
            conn,
            WorkspaceObjectStore(object_store, workspace_id),
            workspace_id,
            data=data,
            name=name,
            kind="other",
            mime_type=mime_type,
            created_by_run_id=saved_by[0] if saved_by else None,
        )
        for run_id in saved_by:
            await conn.execute(
                text(
                    "INSERT INTO run_assets (workspace_id, run_id, asset_id)"
                    " VALUES (:ws, :run, :asset)"
                ),
                {"ws": workspace_id, "run": run_id, "asset": record.id},
            )
    return record.id


async def test_a_run_lists_the_files_it_saved_and_they_download(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> None:
    studio, workspace_id = tenant
    run_id = await _seed_run(admin_engine, workspace_id)
    asset_id = await _seed_asset(
        admin_engine, object_store, workspace_id, saved_by=[run_id], name="Übersicht Q3.pdf"
    )
    headers = await _headers(studio, "read:assets")

    listed = await v1.get(f"/v1/runs/{run_id}/assets", headers=headers)
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["next_cursor"] is None
    [item] = body["items"]
    assert item["id"] == asset_id
    assert item["name"] == "Übersicht Q3.pdf"
    assert item["mime_type"] == "application/pdf"
    assert item["size_bytes"] == len(b"%PDF-1.7 review")
    assert item["run_id"] == run_id

    content = await v1.get(f"/v1/assets/{asset_id}/content", headers=headers)
    assert content.status_code == 200, content.text
    assert content.content == b"%PDF-1.7 review"
    assert content.headers["content-type"] == "application/pdf"
    # Never inline, never sniffed; the Unicode name survives as RFC 5987.
    disposition = content.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert "filename*=UTF-8''%C3%9Cbersicht%20Q3.pdf" in disposition
    assert content.headers["x-content-type-options"] == "nosniff"


async def test_a_run_that_saved_nothing_has_an_empty_page(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    studio, workspace_id = tenant
    run_id = await _seed_run(admin_engine, workspace_id)
    listed = await v1.get(
        f"/v1/runs/{run_id}/assets", headers=await _headers(studio, "read:assets")
    )
    assert listed.status_code == 200, listed.text
    assert listed.json() == {"items": [], "next_cursor": None}


async def test_a_deduped_file_is_listed_under_every_run_that_saved_it(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> None:
    """A replay rendering identical bytes resolves to the first run's row;
    it is still the replay's file."""
    studio, workspace_id = tenant
    first = await _seed_run(admin_engine, workspace_id)
    replay = await _seed_run(admin_engine, workspace_id)
    asset_id = await _seed_asset(admin_engine, object_store, workspace_id, saved_by=[first, replay])
    headers = await _headers(studio, "read:assets")
    for run_id in (first, replay):
        listed = (await v1.get(f"/v1/runs/{run_id}/assets", headers=headers)).json()
        assert [(i["id"], i["run_id"]) for i in listed["items"]] == [(asset_id, run_id)]


async def test_run_assets_page_by_cursor(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> None:
    studio, workspace_id = tenant
    run_id = await _seed_run(admin_engine, workspace_id)
    saved = {
        await _seed_asset(
            admin_engine, object_store, workspace_id, saved_by=[run_id], data=f"part {n}".encode()
        )
        for n in range(3)
    }
    headers = await _headers(studio, "read:assets")
    first = (await v1.get(f"/v1/runs/{run_id}/assets?limit=2", headers=headers)).json()
    assert len(first["items"]) == 2 and first["next_cursor"]
    rest = (
        await v1.get(
            f"/v1/runs/{run_id}/assets?limit=2&cursor={first['next_cursor']}", headers=headers
        )
    ).json()
    assert rest["next_cursor"] is None
    assert {i["id"] for i in first["items"] + rest["items"]} == saved


async def test_a_file_no_run_saved_is_not_found(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> None:
    """An uploaded library asset exists but no run reaches it: it answers
    exactly like an id that was never issued, so status never confirms one."""
    studio, workspace_id = tenant
    uploaded = await _seed_asset(
        admin_engine, object_store, workspace_id, saved_by=(), name="logo.png"
    )
    headers = await _headers(studio, "read:assets")
    for asset_id in (uploaded, str(uuid.uuid4()), "not-a-uuid"):
        response = await v1.get(f"/v1/assets/{asset_id}/content", headers=headers)
        assert response.status_code == 404, f"{asset_id}: {response.text}"
        assert response.json()["error"]["code"] == "not_found"


async def test_another_workspaces_files_are_not_found(
    ws_app: FastAPI,
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> None:
    studio, _ = tenant
    other_studio, other_workspace = await _register(ws_app)
    await other_studio.aclose()
    foreign_run = await _seed_run(admin_engine, other_workspace)
    foreign_asset = await _seed_asset(
        admin_engine, object_store, other_workspace, saved_by=[foreign_run]
    )
    headers = await _headers(studio, "read:assets")
    for route in (f"/v1/runs/{foreign_run}/assets", f"/v1/assets/{foreign_asset}/content"):
        response = await v1.get(route, headers=headers)
        assert response.status_code == 404, f"{route}: {response.text}"
        assert response.json()["error"]["code"] == "not_found"


async def test_read_assets_is_opt_in(
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> None:
    """A default key, and a `read:runs` key, cannot read files: `read:assets`
    is never a default and `read:runs` does not imply it."""
    studio, workspace_id = tenant
    run_id = await _seed_run(admin_engine, workspace_id)
    asset_id = await _seed_asset(admin_engine, object_store, workspace_id, saved_by=[run_id])
    minted = await _mint(studio)
    assert "read:assets" not in minted["scopes"]
    for headers in (
        {"Authorization": f"Bearer {minted['key']}"},
        await _headers(studio, "read:runs"),
    ):
        for route in (f"/v1/runs/{run_id}/assets", f"/v1/assets/{asset_id}/content"):
            response = await v1.get(route, headers=headers)
            assert response.status_code == 403, f"{route}: {response.text}"
            assert response.json()["error"]["code"] == "forbidden"
