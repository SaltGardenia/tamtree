"""Step Workbench 2.1-2.6: a flow's own tests through the API.

The flow's `flow_tests` suite is created the first time it saves a case; its
cases carry a `FlowFixture` (required), report stale steps on read, and can be
seeded from a run or from a bench attempt. Draft eval runs and the gateway
are covered in `test_eval_gateway.py`.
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
from tamtree_engine import draft_definition_key, step_output_key
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_evals import FlowFixture
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.session import AuthDeps
from tamtree_server.evals.case_seeding import checked_step, replayed_in_evals
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}

DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "greet",
            "type": "tamtree.set",
            "position": [1.0, 0.0],
            "params": {"fields": {"greeting": "hello"}},
        },
        {
            "id": "post",
            "type": "tamtree.http_request",
            "position": [2.0, 0.0],
            "params": {"method": "POST", "url": "https://x.invalid/a"},
        },
    ],
    "connections": [
        {"from_node": "start", "to_node": "greet"},
        {"from_node": "greet", "to_node": "post"},
    ],
    "nodes_in_order": ["start", "greet", "post"],
}

FLOW_FIXTURE = {
    "v": 1,
    "scope": {"kind": "flow"},
    "trigger": {"items": [{"json": {"order": 42}}]},
    "mocks": {"greet": {"port": "main", "items": [{"json": {"greeting": "hi"}}]}},
}


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
async def api(
    app_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> AsyncIterator[httpx.AsyncClient]:
    registry = PluginRegistry()
    registry.discover()
    app: FastAPI = create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=object_store,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="flow-tests-secret-0123456789abcdef"),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        registered = await client.post(
            "/api/auth/register",
            json={
                "name": "Flow Tester",
                "email": f"ft-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert registered.status_code == 201, registered.text
        yield client


async def _flow(api: httpx.AsyncClient, name: str = "Invoice reminders") -> dict[str, Any]:
    created = await api.post(
        "/api/flows", json={"name": name, "definition": DEFINITION}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    body: dict[str, Any] = created.json()
    return body


async def test_the_flow_suite_is_created_with_its_first_case(api: httpx.AsyncClient) -> None:
    flow = await _flow(api)
    assert (await api.get(f"/api/flows/{flow['id']}/eval-suites")).json()["own"] is None

    no_fixture = await api.post(
        f"/api/flows/{flow['id']}/test-cases", json={"name": "x"}, headers=CSRF
    )
    assert no_fixture.status_code == 422
    assert no_fixture.json()["error"]["code"] == "fixture_required"

    saved = await api.post(
        f"/api/flows/{flow['id']}/test-cases",
        json={
            "name": "happy path",
            "fixture": FLOW_FIXTURE,
            "assertions": [{"type": "step_status", "step": "post", "status": "succeeded"}],
        },
        headers=CSRF,
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["fixture"]["mocks"]["greet"]["port"] == "main"

    suites = (await api.get(f"/api/flows/{flow['id']}/eval-suites")).json()
    assert suites["own"]["suite"]["name"] == "Tests · Invoice reminders"
    assert suites["own"]["suite"]["kind"] == "flow_tests"
    assert [case["name"] for case in suites["own"]["cases"]] == ["happy path"]

    # A shared suite may carry the same name: the name rule covers shared
    # suites only, and a flow's own suite is unique per flow.
    other = await _flow(api, name="Other flow")
    shared = await api.post("/api/eval-suites", json={"name": "Tests · Other flow"}, headers=CSRF)
    assert shared.status_code == 201, shared.text
    again = await api.post(
        f"/api/flows/{other['id']}/test-cases", json={"fixture": FLOW_FIXTURE}, headers=CSRF
    )
    assert again.status_code == 201, again.text


async def test_a_case_naming_a_deleted_step_reads_as_stale(api: httpx.AsyncClient) -> None:
    flow = await _flow(api)
    saved = await api.post(
        f"/api/flows/{flow['id']}/test-cases",
        json={"fixture": {**FLOW_FIXTURE, "mocks": {"gone": {"items": []}}}},
        headers=CSRF,
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["stale"] == ["gone"]
    bad = await api.patch(
        f"/api/eval-suites/{saved.json()['suite_id']}/cases/{saved.json()['id']}",
        json={"fixture": {"v": 1, "scope": {"kind": "flow"}}},
        headers=CSRF,
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "invalid_fixture"


async def _seed_draft_run(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    store: InMemoryObjectStore,
    flow: dict[str, Any],
    *,
    with_post: bool = False,
    post_failed: bool = False,
) -> str:
    """A finished draft run of `flow`: its snapshot and two recorded steps
    (three with `with_post`, its side-effecting last step; with `post_failed`
    that step failed, leaving no output, and so did the run)."""
    async with admin_engine.begin() as conn:
        ws = str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM flows WHERE id = :id"), {"id": flow["id"]}
                )
            ).scalar_one()
        )
        run_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 0, :status, 'api')"
            ),
            {
                "id": run_id,
                "ws": ws,
                "flow": flow["id"],
                "status": "failed" if post_failed else "succeeded",
            },
        )
        for index, (node, doc) in enumerate(
            [
                ("start", {"main": [{"json": {"order": 42}}]}),
                ("greet", {"main": [{"json": {"greeting": "hello"}}]}),
                *([("post", {"main": [{"json": {"status": 202}}]})] if with_post else []),
            ]
        ):
            failed = post_failed and node == "post"
            ref = None if failed else step_output_key(ws, run_id, node)
            if ref is not None:
                await store.put_json(ref, doc)
            await conn.execute(
                text(
                    "INSERT INTO run_steps (run_id, workspace_id, step_index, node_id,"
                    " node_type, status, output_ref, variables)"
                    " VALUES (:run, :ws, :i, :node, 't', :status, :ref,"
                    " CAST(:vars AS jsonb))"
                ),
                {
                    "run": run_id,
                    "ws": ws,
                    "i": index,
                    "node": node,
                    "status": "failed" if failed else "succeeded",
                    "ref": ref,
                    "vars": json.dumps({"tier": "gold"}),
                },
            )
    await store.put_json(draft_definition_key(ws, run_id), DEFINITION)
    return run_id


async def test_a_case_tests_the_whole_flow(api: httpx.AsyncClient) -> None:
    """A case scoped to one step, or starting
    mid-flow, is refused on every write."""
    flow = await _flow(api)
    for scope in ({"kind": "step", "node": "post"}, {"kind": "from", "node": "greet"}):
        refused = await api.post(
            f"/api/flows/{flow['id']}/test-cases",
            json={"fixture": {**FLOW_FIXTURE, "scope": scope}},
            headers=CSRF,
        )
        assert refused.status_code == 422, refused.text
        assert refused.json()["error"]["code"] == "invalid_fixture"
        assert "whole flow" in refused.json()["error"]["message"]
    saved = await api.post(
        f"/api/flows/{flow['id']}/test-cases", json={"fixture": FLOW_FIXTURE}, headers=CSRF
    )
    assert saved.status_code == 201, saved.text
    gone = await api.post(
        f"/api/flows/{flow['id']}/test-cases/from-attempt", json={"node_id": "post"}, headers=CSRF
    )
    assert gone.status_code in (404, 405)


async def test_seed_a_flow_case_from_a_run(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """Save as test case from a run: the whole flow, its trigger payload, and
    suggested checks on the final output, field by field."""
    flow = await _flow(api)
    run_id = await _seed_draft_run(api, admin_engine, object_store, flow)

    refused = await api.post(
        f"/api/flows/{flow['id']}/test-cases/from-run/{run_id}",
        json={"scope": {"kind": "step", "node": "greet"}},
        headers=CSRF,
    )
    assert refused.status_code == 422, refused.text

    seeded = await api.post(
        f"/api/flows/{flow['id']}/test-cases/from-run/{run_id}",
        json={"name": "Order 42", "suggest_checks": True},
        headers=CSRF,
    )
    assert seeded.status_code == 201, seeded.text
    body = seeded.json()
    assert body["source"] == "run"
    assert body["name"] == "Order 42"
    assert body["fixture"]["scope"] == {"kind": "flow", "node": None}
    # The run's last output is `greet`'s: one check per field.
    assert body["suggested_checks"] == [{"type": "equals", "path": "greeting", "value": "hello"}]
    assert body["assertions"] == []

    # Update the case from the run again: its final-output checks are
    # replaced, a check on a step stays.
    step_check = {"type": "step_status", "step": "greet", "status": "succeeded"}
    patched = await api.patch(
        f"/api/eval-suites/{body['suite_id']}/cases/{body['id']}",
        json={"assertions": [step_check, {"type": "contains", "value": "old"}]},
        headers=CSRF,
    )
    assert patched.status_code == 200, patched.text
    updated = await api.post(
        f"/api/flows/{flow['id']}/test-cases/from-run/{run_id}",
        json={
            "case_id": body["id"],
            "assertions": [{"type": "equals", "path": "greeting", "value": "hello"}],
        },
        headers=CSRF,
    )
    assert updated.status_code == 201, updated.text
    assert [a["type"] for a in updated.json()["assertions"]] == ["step_status", "equals"]


async def test_seed_a_flow_case_from_a_failed_run(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """A failed run is a fair case to save: the step that failed left no
    output, so it isn't mocked (the case runs it), and the steps before it
    are mocked as they ran."""
    flow = await _flow(api)
    run_id = await _seed_draft_run(
        api, admin_engine, object_store, flow, with_post=True, post_failed=True
    )

    seeded = await api.post(
        f"/api/flows/{flow['id']}/test-cases/from-run/{run_id}",
        json={"name": "Failed send", "mock": ["greet", "post"]},
        headers=CSRF,
    )
    assert seeded.status_code == 201, seeded.text
    fixture = seeded.json()["fixture"]
    assert set(fixture["mocks"]) == {"greet"}


async def test_a_case_saved_from_a_run_pins_every_output_and_records_its_settings(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """By default every step that succeeded is pinned (the
    trigger's items are the case's trigger, a failed step runs), each pin
    records the settings that made its output, and nothing is overridden.
    The suggested checks read past the pins Evals doesn't replay: only
    a step that sends something stays stubbed there."""
    flow = await _flow(api)
    run_id = await _seed_draft_run(
        api, admin_engine, object_store, flow, with_post=True, post_failed=True
    )
    changed = json.loads(json.dumps(DEFINITION))
    changed["nodes"][1]["params"] = {"fields": {"greeting": "bonjour"}}
    assert (
        await api.put(f"/api/flows/{flow['id']}", json={"definition": changed}, headers=CSRF)
    ).status_code == 200

    seeded = await api.post(
        f"/api/flows/{flow['id']}/test-cases/from-run/{run_id}",
        json={"suggest_checks": True},
        headers=CSRF,
    )
    assert seeded.status_code == 201, seeded.text
    body = seeded.json()
    fixture = body["fixture"]
    assert set(fixture["mocks"]) == {"greet"}
    greet = fixture["mocks"]["greet"]
    assert greet["items"] == [{"json": {"greeting": "hello"}}]
    assert greet.get("replay", True) is True  # left out while pinned
    assert greet["recorded"]["params"]["fields"] == {"greeting": "hello"}
    assert greet["recorded"]["at_run"] == run_id
    assert greet["recorded"]["definition_hash"] == fixture["basis"]["definition_hash"]
    assert fixture["overrides"] == {}
    assert body["config_differences"] == {"greet": ["fields"]}
    # What the dialog offers to keep: every step's settings as they ran.
    assert body["config_ran"]["greet"]["fields"] == {"greeting": "hello"}
    assert body["config_ran"]["post"]["method"] == "POST"
    # `greet` is pinned but sends nothing, so Evals runs it: the checks read it.
    assert body["checked_step"] == body["output_step"] == "greet"
    assert body["suggested_checks"] == [{"type": "equals", "path": "greeting", "value": "hello"}]


async def test_a_case_saved_from_a_resumed_run_pins_a_reused_output_as_its_source_made_it(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """A step the resumed run reused was made by the run it
    was reused from. Its pin records that run and that run's settings, so a
    reuse of a step that had changed since (here `greet`, now "bonjour")
    doesn't read as made by today's settings."""
    flow = await _flow(api)
    source_run = await _seed_draft_run(api, admin_engine, object_store, flow)
    resumed = await _seed_draft_run(api, admin_engine, object_store, flow)
    changed = json.loads(json.dumps(DEFINITION))
    changed["nodes"][1]["params"] = {"fields": {"greeting": "bonjour"}}
    async with admin_engine.begin() as conn:
        ws = str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM flows WHERE id = :id"), {"id": flow["id"]}
                )
            ).scalar_one()
        )
        await conn.execute(
            text(
                "UPDATE run_steps SET origin = 'pinned', source = 'recorded',"
                " source_run_id = :source, stale = true"
                " WHERE run_id = :run AND node_id = 'greet'"
            ),
            {"source": source_run, "run": resumed},
        )
    await object_store.put_json(draft_definition_key(ws, resumed), changed)

    seeded = await api.post(
        f"/api/flows/{flow['id']}/test-cases/from-run/{resumed}", json={}, headers=CSRF
    )
    assert seeded.status_code == 201, seeded.text
    fixture = seeded.json()["fixture"]
    greet = fixture["mocks"]["greet"]
    assert greet["items"] == [{"json": {"greeting": "hello"}}]
    assert greet["recorded"]["at_run"] == source_run
    assert greet["recorded"]["params"]["fields"] == {"greeting": "hello"}
    assert greet["recorded"]["definition_hash"] != fixture["basis"]["definition_hash"]


async def test_an_unpinned_step_keeps_its_recording_and_may_run_live(
    api: httpx.AsyncClient,
) -> None:
    """`replay: false` keeps the output and its record in the
    case without replaying it, so the step can also be allowed live."""
    flow = await _flow(api)
    fixture = {
        **FLOW_FIXTURE,
        "mocks": {"post": {"items": [{"json": {"status": 202}}], "replay": False}},
        "live": ["post"],
    }
    saved = await api.post(
        f"/api/flows/{flow['id']}/test-cases", json={"fixture": fixture}, headers=CSRF
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["fixture"]["mocks"]["post"]["replay"] is False
    replaying = {**fixture, "mocks": {"post": {"items": []}}}
    refused = await api.post(
        f"/api/flows/{flow['id']}/test-cases", json={"fixture": replaying}, headers=CSRF
    )
    assert refused.status_code == 422, refused.text


async def test_an_unpinned_step_runs_in_the_plan(api: httpx.AsyncClient) -> None:
    """The editor's plan replays a case's pin, and runs a step
    the case unpinned (`replay: false`) as if it had no mock."""
    flow = await _flow(api)
    plans: dict[bool, dict[str, str]] = {}
    for replay in (True, False):
        mock: dict[str, Any] = {"items": [{"json": {"greeting": "hi"}}], "replay": replay}
        fixture = {**FLOW_FIXTURE, "mocks": {"greet": mock}}
        saved = await api.post(
            f"/api/flows/{flow['id']}/test-cases",
            json={"name": f"replay {replay}", "fixture": fixture},
            headers=CSRF,
        )
        assert saved.status_code == 201, saved.text
        plan = await api.post(
            f"/api/flows/{flow['id']}/run-plan", json={"case_id": saved.json()["id"]}, headers=CSRF
        )
        assert plan.status_code == 200, plan.text
        plans[replay] = {step["node_id"]: step["how"] for step in plan.json()["plan"]}
    assert plans[True]["greet"] != "run"
    assert plans[False]["greet"] == "run"


async def test_draft_pins_become_the_default_case_and_merge_after(api: httpx.AsyncClient) -> None:
    """6.2: pins move into the flow's Default case — the trigger's pin
    is its trigger items, every other pin a mock on its port."""
    flow = await _flow(api, name="Pinned flow")
    body = {
        "pins": {
            "start": [{"json": {"order": 1}}],
            "greet": [{"json": {"greeting": "hi"}}],
        },
        "triggers": ["start"],
    }
    first = await api.post(
        f"/api/flows/{flow['id']}/test-cases/default-from-pins", json=body, headers=CSRF
    )
    assert first.status_code == 200, first.text
    fixture = first.json()["fixture"]
    assert first.json()["name"] == "Default"
    assert fixture["trigger"]["items"] == [{"json": {"order": 1}}]
    # The trigger the items belong to is recorded with them.
    assert fixture["trigger"]["node"] == "start"
    assert fixture["mocks"] == {"greet": {"port": "main", "items": [{"json": {"greeting": "hi"}}]}}

    again = await api.post(
        f"/api/flows/{flow['id']}/test-cases/default-from-pins",
        json={"pins": {"post": [{"json": {"status": 201}}]}, "ports": {"post": "main"}},
        headers=CSRF,
    )
    assert again.json()["id"] == first.json()["id"]
    assert set(again.json()["fixture"]["mocks"]) == {"greet", "post"}
    assert again.json()["fixture"]["trigger"]["items"] == [{"json": {"order": 1}}]


# -- ------------------------------------------------


async def test_a_case_saved_from_a_run_records_its_basis_and_reads_drift(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """Saving a run stamps the run's definition as the case's basis; once
    the draft changes the case reads `basis_changed`, and a variable the draft
    doesn't declare reads as stale."""
    flow = await _flow(api)
    run_id = await _seed_draft_run(api, admin_engine, object_store, flow)
    seeded = await api.post(
        f"/api/flows/{flow['id']}/test-cases/from-run/{run_id}", json={}, headers=CSRF
    )
    assert seeded.status_code == 201, seeded.text
    body = seeded.json()
    assert body["fixture"]["basis"]["flow_version"] is None  # a draft run
    assert len(body["fixture"]["basis"]["definition_hash"]) == 16
    assert body["basis_changed"] is False

    # Moving a step on the canvas is not a change a test case notices.
    moved = json.loads(json.dumps(DEFINITION))
    moved["nodes"][1]["position"] = [9.0, 9.0]
    assert (
        await api.put(f"/api/flows/{flow['id']}", json={"definition": moved}, headers=CSRF)
    ).status_code == 200
    cases = (await api.get(f"/api/flows/{flow['id']}/eval-suites")).json()["own"]["cases"]
    assert cases[0]["basis_changed"] is False

    changed = json.loads(json.dumps(moved))
    changed["nodes"][1]["params"] = {"fields": {"greeting": "bonjour"}}
    assert (
        await api.put(f"/api/flows/{flow['id']}", json={"definition": changed}, headers=CSRF)
    ).status_code == 200
    patched = await api.patch(
        f"/api/eval-suites/{body['suite_id']}/cases/{body['id']}",
        json={"fixture": {**body["fixture"], "variables": {"tier": "gold"}}},
        headers=CSRF,
    )
    assert patched.status_code == 200, patched.text
    case = (await api.get(f"/api/flows/{flow['id']}/eval-suites")).json()["own"]["cases"][0]
    assert case["basis_changed"] is True
    assert case["stale_variables"] == ["tier"]


async def test_checks_saved_from_a_run_never_read_a_stub(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """The run's last step (`post`) is side-effecting, so it is stubbed in
    the case; the suggested checks read `greet`, the nearest step before it
    that really runs, instead of comparing the stub with itself."""
    flow = await _flow(api)
    run_id = await _seed_draft_run(api, admin_engine, object_store, flow, with_post=True)
    seeded = await api.post(
        f"/api/flows/{flow['id']}/test-cases/from-run/{run_id}",
        json={"suggest_checks": True},
        headers=CSRF,
    )
    assert seeded.status_code == 201, seeded.text
    body = seeded.json()
    assert "post" in body["fixture"]["mocks"]
    assert body["output_step"] == "post"
    assert body["checked_step"] == "greet"
    assert body["suggested_checks"] == [
        {"type": "equals", "path": "greeting", "value": "hello", "step": "greet"}
    ]

    # `greet` pinned too still runs in Evals (it sends
    # nothing), so the checks still read it.
    both = await api.post(
        f"/api/flows/{flow['id']}/test-cases/from-run/{run_id}",
        json={"suggest_checks": True, "mock": ["greet", "post"]},
        headers=CSRF,
    )
    assert both.status_code == 201, both.text
    assert set(both.json()["fixture"]["mocks"]) == {"greet", "post"}
    assert both.json()["checked_step"] == "greet"


def test_keep_in_evals_can_leave_nothing_under_test() -> None:
    """A recorded pin on a step that sends nothing runs in
    Evals unless marked Keep in Evals; with every step before the output
    kept, nothing is under test. A stub with no record always replays."""
    registry = PluginRegistry()
    registry.discover()
    manifests = {name: impl.manifest for name, impl in registry.nodes().items()}
    definition = FlowDefinition.model_validate(DEFINITION)
    recorded: dict[str, Any] = {"params": {}}

    def fixture(greet: dict[str, Any]) -> FlowFixture:
        return FlowFixture.model_validate(
            {
                **FLOW_FIXTURE,
                "mocks": {"greet": {"items": [], **greet}, "post": {"recorded": recorded}},
            }
        )

    runs = replayed_in_evals(fixture({"recorded": recorded}), definition, manifests)
    assert runs == {"post"}
    assert checked_step(definition, manifests, "post", runs) == "greet"
    kept = replayed_in_evals(
        fixture({"recorded": recorded, "in_evals": True}), definition, manifests
    )
    assert kept == {"greet", "post"}
    assert checked_step(definition, manifests, "post", kept) is None
    assert replayed_in_evals(fixture({}), definition, manifests) == {"greet", "post"}


async def test_the_template_is_a_valid_suite_naming_the_flow(api: httpx.AsyncClient) -> None:
    """The downloaded template imports as it stands."""
    flow = await _flow(api)
    template = await api.get(f"/api/flows/{flow['id']}/test-cases/template")
    assert template.status_code == 200, template.text
    assert template.headers["content-type"].startswith("application/yaml")
    assert 'filename="invoice-reminders-tests.yaml"' in template.headers["content-disposition"]
    text_body = template.text
    assert "#   post   tamtree.http_request" in text_body
    assert "{type: step_status, step: greet, status: succeeded}" in text_body

    suite_id = (
        await api.post(
            f"/api/flows/{flow['id']}/test-cases", json={"fixture": FLOW_FIXTURE}, headers=CSRF
        )
    ).json()["suite_id"]
    imported = await api.post(
        f"/api/eval-suites/{suite_id}/import", json={"content": text_body}, headers=CSRF
    )
    assert imported.status_code == 200, imported.text
    assert imported.json() == {
        "created": ["Example case"],
        "updated": [],
        "warnings": [],
        "dry_run": False,
        "issues": {},
    }


async def test_cases_export_and_import_by_name(api: httpx.AsyncClient) -> None:
    """Export, edit, import — a case with an existing name is replaced,
    a new one added, and a dry run writes nothing."""
    flow = await _flow(api)
    saved = await api.post(
        f"/api/flows/{flow['id']}/test-cases",
        json={
            "name": "Order 42",
            "fixture": FLOW_FIXTURE,
            "assertions": [{"type": "equals", "path": "greeting", "value": "hi"}],
        },
        headers=CSRF,
    )
    suite_id = saved.json()["suite_id"]
    exported = await api.get(f"/api/eval-suites/{suite_id}/export")
    assert exported.status_code == 200, exported.text
    assert "Order 42" in exported.text and "suite_kind: flow_tests" in exported.text
    one = await api.get(f"/api/eval-suites/{suite_id}/export?case_id={saved.json()['id']}")
    assert 'filename="invoice-reminders-order-42.yaml"' in one.headers["content-disposition"]

    edited = exported.text.replace("value: hi", "value: hello") + (
        "  - name: Order 43\n"
        "    fixture:\n"
        "      trigger:\n"
        "        items:\n"
        "        - json: {order: 43}\n"
        "    assertions: []\n"
    )
    dry = await api.post(
        f"/api/eval-suites/{suite_id}/import",
        json={"content": edited, "dry_run": True},
        headers=CSRF,
    )
    assert dry.status_code == 200, dry.text
    assert dry.json()["created"] == ["Order 43"] and dry.json()["updated"] == ["Order 42"]
    cases = (await api.get(f"/api/flows/{flow['id']}/eval-suites")).json()["own"]["cases"]
    assert [case["name"] for case in cases] == ["Order 42"]

    done = await api.post(
        f"/api/eval-suites/{suite_id}/import", json={"content": edited}, headers=CSRF
    )
    assert done.status_code == 200, done.text
    cases = (await api.get(f"/api/flows/{flow['id']}/eval-suites")).json()["own"]["cases"]
    assert [(c["name"], c["source"]) for c in cases] == [
        ("Order 42", "manual"),
        ("Order 43", "manual"),
    ]
    assert cases[0]["id"] == saved.json()["id"]
    assert cases[0]["assertions"][0]["value"] == "hello"


async def test_an_import_with_problems_writes_nothing_and_names_each(
    api: httpx.AsyncClient,
) -> None:
    flow = await _flow(api)
    suite_id = (
        await api.post(
            f"/api/flows/{flow['id']}/test-cases", json={"fixture": FLOW_FIXTURE}, headers=CSRF
        )
    ).json()["suite_id"]
    content = (
        "apiVersion: tamtree.dev/v1\nkind: EvalSuite\nmetadata: {name: t}\n"
        "spec:\n  suite_kind: flow_tests\n  flow: invoice-reminders\n  cases:\n"
        "  - name: A\n    fixture: {trigger: {items: []}}\n    assertions: [{type: nope}]\n"
        "  - name: A\n    fixture: {mocks: {}}\n"
    )
    refused = await api.post(
        f"/api/eval-suites/{suite_id}/import", json={"content": content}, headers=CSRF
    )
    assert refused.status_code == 422, refused.text
    detail = refused.json()["error"]["detail"]
    assert any(line.startswith('cases[0] "A" → assertions[0]') for line in detail)
    assert any("cases[1]" in line and "same name" in line for line in detail)
    assert any(line.startswith('cases[1] "A" → fixture') for line in detail)
    cases = (await api.get(f"/api/flows/{flow['id']}/eval-suites")).json()["own"]["cases"]
    assert len(cases) == 1


async def test_a_case_saved_from_a_run_keeps_the_settings_it_ran_with(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """`all` keeps every step's settings as the
    run ran them; `differences` keeps only what the workflow has changed
    since; the response says what differs either way."""
    flow = await _flow(api)
    run_id = await _seed_draft_run(api, admin_engine, object_store, flow)
    changed = json.loads(json.dumps(DEFINITION))
    changed["nodes"][1]["params"] = {"fields": {"greeting": "bonjour"}}
    assert (
        await api.put(f"/api/flows/{flow['id']}", json={"definition": changed}, headers=CSRF)
    ).status_code == 200

    everything = await api.post(
        f"/api/flows/{flow['id']}/test-cases/from-run/{run_id}",
        json={"keep_config": "all"},
        headers=CSRF,
    )
    assert everything.status_code == 201, everything.text
    body = everything.json()
    assert body["fixture"]["overrides"]["greet"]["fields"] == {"greeting": "hello"}
    assert body["fixture"]["overrides"]["post"]["method"] == "POST"
    assert body["fixture"]["basis"]["steps"]["greet"] == "tamtree.set"
    assert body["config_differences"] == {"greet": ["fields"]}
    assert body["config_not_kept"] == []
    assert body["issues"] == []

    only = await api.post(
        f"/api/flows/{flow['id']}/test-cases/from-run/{run_id}",
        json={"keep_config": "differences"},
        headers=CSRF,
    )
    assert only.status_code == 201, only.text
    assert only.json()["fixture"]["overrides"] == {"greet": {"fields": {"greeting": "hello"}}}


async def test_a_case_that_no_longer_fits_lists_its_issues_and_is_refused(
    api: httpx.AsyncClient,
) -> None:
    """A kept setting the step doesn't have reads as an issue with
    its fix, and the editor won't run the case until it's fixed."""
    flow = await _flow(api)
    saved = await api.post(
        f"/api/flows/{flow['id']}/test-cases",
        json={"fixture": {**FLOW_FIXTURE, "overrides": {"post": {"verb": "x"}}}},
        headers=CSRF,
    )
    assert saved.status_code == 201, saved.text
    [issue] = saved.json()["issues"]
    assert (issue["kind"], issue["step"], issue["setting"], issue["fix"]) == (
        "setting_unknown",
        "post",
        "verb",
        "drop_setting",
    )
    refused = await api.post(
        f"/api/flows/{flow['id']}/run-plan", json={"case_id": saved.json()["id"]}, headers=CSRF
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "case_incompatible"
    assert "no setting `verb`" in refused.json()["error"]["message"]


async def test_a_case_result_names_the_version_it_ran_on(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A case's last verdict carries the definition it ran
    on — 0 for the draft, N for a published version — so the editor can label
    it rather than let a v1 result pass for the draft's."""
    flow = await _flow(api)
    saved = await api.post(
        f"/api/flows/{flow['id']}/test-cases",
        json={"name": "happy path", "fixture": FLOW_FIXTURE},
        headers=CSRF,
    )
    assert saved.status_code == 201, saved.text
    case_id, suite_id = saved.json()["id"], saved.json()["suite_id"]
    async with admin_engine.begin() as conn:
        ws = (
            await conn.execute(
                text("SELECT workspace_id FROM flows WHERE id = :id"), {"id": flow["id"]}
            )
        ).scalar_one()
        # Older: a draft run; newer: a run of v2. The newest speaks for the case.
        for version in (0, 2):
            await conn.execute(
                text(
                    "INSERT INTO eval_runs"
                    " (id, workspace_id, suite_id, flow_id, flow_version, status, results)"
                    " VALUES (:id, :ws, :suite, :flow, :ver, 'succeeded', CAST(:results AS jsonb))"
                ),
                {
                    "id": str(uuid7()),
                    "ws": ws,
                    "suite": suite_id,
                    "flow": flow["id"],
                    "ver": version,
                    "results": json.dumps([{"case_id": case_id, "passed": True, "results": []}]),
                },
            )
    (case,) = (await api.get(f"/api/flows/{flow['id']}/eval-suites")).json()["own"]["cases"]
    assert case["last"]["passed"] is True
    assert case["last"]["flow_version"] == 2


# -- A crew's test case is a turn -------------------


async def test_a_crew_case_is_written_by_hand_without_a_fixture(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A crew has no steps to scope or stub, so a hand-written case in its suite
    is a turn — `{message, history}` and checks on the reply — with no fixture,
    the same as one saved from a turn. A workflow's case still needs one."""
    flow = await _flow(api, "Book club crew")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE flows SET flow_type = 'crew' WHERE id = :id"), {"id": flow["id"]}
        )
    turn = {
        "message": "Who wrote it?",
        "history": [
            {"role": "user", "content": "Which novel has a white whale?"},
            {"role": "assistant", "content": "Moby-Dick."},
        ],
    }
    saved = await api.post(
        f"/api/flows/{flow['id']}/test-cases",
        json={
            "name": "author",
            "input": turn,
            "assertions": [{"type": "contains", "value": "Melville"}],
        },
        headers=CSRF,
    )
    assert saved.status_code == 201, saved.text
    case = saved.json()
    assert case["fixture"] is None
    assert case["input"] == turn

    edited = await api.patch(
        f"/api/eval-suites/{case['suite_id']}/cases/{case['id']}",
        json={"input": {**turn, "message": "Who is the captain?"}, "fixture": None},
        headers=CSRF,
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["input"]["message"] == "Who is the captain?"


async def test_a_crew_turn_is_saved_as_its_message_and_the_turns_before_it(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """Turn 3 of a chat: the case asks turn 3's message after replaying turns
    1 and 2 (each one's message and the lead's reply: the run's answer, else
    its last `said`), and its judge reads turn 3's reply. No fixture."""
    flow = await _flow(api, "Book club crew")
    async with admin_engine.begin() as conn:
        ws = str(
            (
                await conn.execute(
                    text(
                        "UPDATE flows SET flow_type = 'crew' WHERE id = :id RETURNING workspace_id"
                    ),
                    {"id": flow["id"]},
                )
            ).scalar_one()
        )
        conversation = str(uuid7())
        await conn.execute(
            text("INSERT INTO conversations (id, workspace_id, flow_id) VALUES (:id, :ws, :f)"),
            {"id": conversation, "ws": ws, "f": flow["id"]},
        )
        turns = []
        for n, (asked, answer, said) in enumerate(
            [
                ("Which novel has a white whale?", "Moby-Dick.", None),
                ("Who is the captain?", None, "Ahab."),
                ("Who wrote it?", "Herman Melville.", None),
            ],
            start=1,
        ):
            run_id = str(uuid7())
            output_ref = None
            if answer is not None:
                output_ref = f"ws/{ws}/runs/{run_id}/output.json"
                await object_store.put_json(output_ref, {"main": [{"json": {"answer": answer}}]})
            await conn.execute(
                text(
                    "INSERT INTO runs (id, workspace_id, flow_id, conversation_id, status,"
                    " trigger_type, output_ref, created_at)"
                    " VALUES (:id, :ws, :f, :c, 'succeeded', 'chat', :out,"
                    " now() - make_interval(mins => 10 - :n))"
                ),
                {
                    "id": run_id,
                    "ws": ws,
                    "f": flow["id"],
                    "c": conversation,
                    "out": output_ref,
                    "n": n,
                },
            )
            events: list[tuple[str, str | None, dict[str, Any]]] = [
                ("human_message", None, {"content": asked})
            ]
            events.append(("think", None, {"said": True, "summary": said or answer}))
            events.append(("think", "Fact Checker", {"said": True, "summary": "A member's."}))
            for seq, (event, member, payload) in enumerate(events, start=1):
                await conn.execute(
                    text(
                        "INSERT INTO run_events (workspace_id, run_id, seq, event, member, payload)"
                        " VALUES (:ws, :run, :seq, :event, :member, CAST(:payload AS jsonb))"
                    ),
                    {
                        "ws": ws,
                        "run": run_id,
                        "seq": seq,
                        "event": event,
                        "member": member,
                        "payload": json.dumps(payload),
                    },
                )
            turns.append(run_id)

    saved = await api.post(
        f"/api/flows/{flow['id']}/test-cases/from-run/{turns[2]}",
        json={"suggest_checks": True},
        headers=CSRF,
    )
    assert saved.status_code == 201, saved.text
    case = saved.json()
    assert case["fixture"] is None
    assert case["input"] == {
        "message": "Who wrote it?",
        "history": [
            {"role": "user", "content": "Which novel has a white whale?"},
            {"role": "assistant", "content": "Moby-Dick."},
            {"role": "user", "content": "Who is the captain?"},
            {"role": "assistant", "content": "Ahab."},
        ],
    }
    [judge] = case["assertions"]
    assert judge["type"] == "judge"
    assert "Herman Melville." in judge["rubric"]

    # Turn 1 has no turns before it: just its message.
    first = await api.post(
        f"/api/flows/{flow['id']}/test-cases/from-run/{turns[0]}", json={}, headers=CSRF
    )
    assert first.status_code == 201, first.text
    assert first.json()["input"] == {"message": "Which novel has a white whale?"}
