"""In-editor Run Code endpoint: the gates + execution behind
`POST /api/flows/{flow_id}/nodes/{node_id}/test-code`.

Per-role authorization (viewer 403, editor+ allowed) is covered generically by
the authz-matrix suite via this route's `ROUTE_TABLE` entry. Here we
cover: the happy path (output + captured logs through the *shared* runtime),
sanitized errors, the timeout kill, the hosted profile running code too (ST-12,
reversed 2026-11-11), and the per-workspace rate limit (429). No live worker:
the endpoint runs the subprocess sandbox synchronously in-process."""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.platform.ratelimit import RateLimited
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x02" * 32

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
def store() -> InMemoryObjectStore:
    """Where a seeded run's step outputs live. The scope reads an open run's
    stored documents, so the tests that exercise that need the same store the
    app was built with — hence a fixture rather than an inline construction."""
    return InMemoryObjectStore()


@pytest.fixture
def app(
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    registry: PluginRegistry,
    store: InMemoryObjectStore,
) -> FastAPI:
    return create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=EnvelopeCrypto(ROOT_KEY),
            object_store=store,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="code-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Code Tester",
                "email": f"code-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _code_flow(api: httpx.AsyncClient) -> str:
    resp = await api.post(
        "/api/flows", json={"name": "code flow", "definition": CODE_FLOW}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def _run(api: httpx.AsyncClient, flow_id: str, **body: Any) -> httpx.Response:
    return await api.post(f"/api/flows/{flow_id}/nodes/run/test-code", json=body, headers=CSRF)


async def test_run_code_returns_output_and_captured_logs(api: httpx.AsyncClient) -> None:
    flow_id = await _code_flow(api)
    resp = await _run(
        api,
        flow_id,
        language="python",
        code="print('hi')\nitems = [{'json': {'n': inputs['x'] + 1}}]",
        input_data=[{"key": "x", "value": 5}],
        sample_items=[{"json": {}}],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["items"] == [{"json": {"n": 6}}]
    assert body["logs"] == ["hi"]


async def test_a_failed_run_returns_what_the_code_printed(api: httpx.AsyncClient) -> None:
    """End to end: the launcher keeps the output, the runtime carries it on a
    failed result, and this endpoint reports it. Missing any one link, the Logs
    pane tells an author to add the print they are already looking at."""
    flow_id = await _code_flow(api)
    resp = await _run(
        api,
        flow_id,
        language="python",
        code="print('reached step 1')\nprint('reached step 2')\nraise ValueError('boom')",
        sample_items=[{"json": {}}],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert body["logs"] == ["reached step 1", "reached step 2"]
    assert body["error"] == "ValueError: boom"


async def test_a_failed_run_says_which_line_of_the_code_broke(api: httpx.AsyncClient) -> None:
    """The panel paints this line in the editor: it is the gutter's own number
    (the code runs verbatim), carried as an int so no text rides along with it."""
    flow_id = await _code_flow(api)
    resp = await _run(
        api,
        flow_id,
        language="python",
        code="rows = items\nfirst = rows[0]\nvalue = first['json']['missing']\n",
        sample_items=[{"json": {}}],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert body["error_line"] == 3


async def test_a_successful_run_names_no_line(api: httpx.AsyncClient) -> None:
    flow_id = await _code_flow(api)
    resp = await _run(api, flow_id, language="python", code="items = items\n")
    assert resp.status_code == 200, resp.text
    assert resp.json()["error_line"] is None


async def test_a_failure_before_the_sandbox_reports_no_logs(api: httpx.AsyncClient) -> None:
    # An unresolvable Inputs row fails ahead of execution: nothing ran, so
    # "nothing printed" is the honest answer rather than an empty pane implying
    # the code was silent.
    flow_id = await _code_flow(api)
    resp = await _run(
        api,
        flow_id,
        language="python",
        code="print('never reached')\nitems = []",
        # A malformed expression: rejected by the resolver, before execution.
        input_data=[{"key": "x", "value": "{{ $json[ }}"}],
        sample_items=[{"json": {}}],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert not body["logs"]


#  — `$vars` reaches the editor's scope, end to end over HTTP.
#
# The endpoint reads the *draft*, so this needs no run and no request field:
# what the author declared in Flow settings is what Run Code resolves against,
# which is what the first step of a real run would see.
VARS_FLOW: dict[str, Any] = {
    **CODE_FLOW,
    "variables": [
        {"name": "retries", "type": "number", "default": 3},
        {"name": "unset", "type": "string"},
    ],
}


async def _vars_flow(api: httpx.AsyncClient) -> str:
    resp = await api.post(
        "/api/flows", json={"name": "vars flow", "definition": VARS_FLOW}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def test_run_code_resolves_vars_from_the_drafts_declared_defaults(
    api: httpx.AsyncClient,
) -> None:
    flow_id = await _vars_flow(api)
    resp = await _run(
        api,
        flow_id,
        language="python",
        code="items = [{'json': {'n': inputs['attempts']}}]",
        input_data=[{"key": "attempts", "value": "{{ $vars['retries'] }}"}],
        sample_items=[{"json": {}}],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # The bug: this used to be `None`, silently, while a real run gave 3.
    assert body["ok"] is True, body
    assert body["items"] == [{"json": {"n": 3}}]


async def test_run_code_reports_which_starting_values_it_used(api: httpx.AsyncClient) -> None:
    flow_id = await _vars_flow(api)
    resp = await _run(api, flow_id, language="python", code="items = []")
    assert resp.status_code == 200, resp.text
    # A declared variable with no default is reported as `None`, not omitted:
    # "unset" and "undeclared" are different facts and the pane says which.
    assert resp.json()["variables"] == {"retries": 3, "unset": None}


async def test_a_failed_run_still_reports_the_starting_values(api: httpx.AsyncClient) -> None:
    # This is when the question is asked hardest — the code did not work, and
    # "what was $vars" is the first thing to check.
    flow_id = await _vars_flow(api)
    resp = await _run(api, flow_id, language="python", code="raise ValueError('boom')")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert body["variables"] == {"retries": 3, "unset": None}


# The Inputs rows, as this test resolved them.
#
# The editor draws a row's `{{ }}` and the `inputs['name']` its code reads on one
# card and never the value between them, which is the whole reported confusion.
# The dict already existed here; it was simply never reported.


async def test_run_code_reports_the_inputs_it_resolved(api: httpx.AsyncClient) -> None:
    flow_id = await _vars_flow(api)
    resp = await _run(
        api,
        flow_id,
        language="python",
        code="items = []",
        input_data=[
            {"key": "attempts", "value": "{{ $vars['retries'] }}"},
            {"key": "who", "value": "{{ $json['name'] }}"},
            {"key": "literal", "value": "just text"},
        ],
        sample_items=[{"json": {"name": "ada"}}],
    )
    assert resp.status_code == 200, resp.text
    # Every kind of row resolves through the one engine the sandbox was handed:
    # a variable, an expression over the sample item, and a plain literal.
    assert resp.json()["inputs"] == {"attempts": 3, "who": "ada", "literal": "just text"}


BRANCH_FLOW: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "gate",
            "type": "tamtree.if",
            "position": [1.0, 0.0],
            "params": {"condition": "true"},
        },
        {
            "id": "run",
            "type": "tamtree.code",
            "position": [2.0, 0.0],
            "params": {"language": "python", "code": "items = items"},
        },
    ],
    "connections": [
        {"from_node": "start", "to_node": "gate"},
        {"from_node": "gate", "from_port": "true", "to_node": "run"},
    ],
    "nodes_in_order": ["start", "gate", "run"],
    # A pin is stored per *node* — it cannot say which branch these came out of.
    "pinned_data": {"gate": [{"json": {"email": "ada@acme.io"}}]},
}


async def test_run_code_resolves_a_reference_to_a_branch_of_a_pinned_step(
    api: httpx.AsyncClient,
) -> None:
    """The editor must resolve what the picker writes. Offering
    `$node("gate", "true")` in the step panel while the editor's own sample
    scope knew only `main` would mean a row that runs fine and refuses to be
    tested — so a pinned step's items are seeded under every port its manifest
    declares."""
    resp = await api.post(
        "/api/flows", json={"name": "branch flow", "definition": BRANCH_FLOW}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    flow_id = str(resp.json()["id"])
    run = await _run(
        api,
        flow_id,
        language="python",
        code="items = []",
        input_data=[
            {"key": "on_true", "value": "{{ $node('gate', 'true').json['email'] }}"},
            {"key": "on_false", "value": "{{ $node('gate', 'false').json['email'] }}"},
        ],
        sample_items=[{"json": {}}],
    )
    assert run.status_code == 200, run.text
    body = run.json()
    # Both branches answer, because a pin records the items and not the split.
    assert body["inputs"] == {"on_true": "ada@acme.io", "on_false": "ada@acme.io"}


async def test_run_code_still_refuses_a_port_the_step_does_not_declare(
    api: httpx.AsyncClient,
) -> None:
    """Seeding the declared ports is not the same as accepting any name: an
    undeclared port is a typo, and the error naming the real ports is the whole
    point of the engine change it comes from."""
    resp = await api.post(
        "/api/flows", json={"name": "branch flow", "definition": BRANCH_FLOW}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    flow_id = str(resp.json()["id"])
    run = await _run(
        api,
        flow_id,
        language="python",
        code="items = []",
        input_data=[{"key": "x", "value": "{{ $node('gate', 'maybe').json['email'] }}"}],
        sample_items=[{"json": {}}],
    )
    assert run.status_code == 200, run.text
    body = run.json()
    assert body["ok"] is False
    assert "maybe" in body["error"]


async def test_run_code_resolves_a_step_that_has_no_pin_at_all(
    api: httpx.AsyncClient,
) -> None:
    """The node half of the same bug the branch seeding fixed the port half of.

    The scope used to be built from `pinned_data` alone, so a step with no pin
    was not in it and `$node("start")` came back as `unknown node 'start'` — a
    typo's error for a reference the picker itself offers and a run resolves
    fine. Every node the flow declares is now seeded with the ports its manifest
    declares, so an unpinned step reads as "has produced nothing", which is what
    it is."""
    resp = await api.post(
        "/api/flows", json={"name": "branch flow", "definition": BRANCH_FLOW}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    flow_id = str(resp.json()["id"])
    run = await _run(
        api,
        flow_id,
        language="python",
        code="items = []",
        # `start` is in the flow and carries no pin.
        input_data=[{"key": "from_start", "value": "{{ $node('start').json }}"}],
        sample_items=[{"json": {}}],
    )
    assert run.status_code == 200, run.text
    body = run.json()
    assert body["ok"] is True, body
    # A declared port that received nothing is `[]`, and `.json` off an empty
    # list is `None` — "nothing there", never "no such step".
    assert body["inputs"] == {"from_start": None}


async def test_run_code_still_refuses_a_step_that_is_not_in_the_flow(
    api: httpx.AsyncClient,
) -> None:
    """Seeding every declared node is not the same as accepting any name. A
    reference to a step the flow does not have is a typo in the editor exactly
    as it is in a run, and must keep saying so."""
    resp = await api.post(
        "/api/flows", json={"name": "branch flow", "definition": BRANCH_FLOW}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    flow_id = str(resp.json()["id"])
    run = await _run(
        api,
        flow_id,
        language="python",
        code="items = []",
        input_data=[{"key": "x", "value": "{{ $node('nowhere').json }}"}],
        sample_items=[{"json": {}}],
    )
    assert run.status_code == 200, run.text
    body = run.json()
    assert body["ok"] is False
    assert "nowhere" in body["error"]


async def _seed_run(
    api: httpx.AsyncClient,
    store: InMemoryObjectStore,
    engine: AsyncEngine,
    flow_id: str,
    outputs: dict[str, dict[str, list[dict[str, Any]]]],
) -> str:
    """A finished run for `flow_id` whose steps produced `outputs`
    (node -> port -> items), stored the way a real run stores them."""
    from sqlalchemy import text

    run_id = str(uuid.uuid4())
    me = await api.get("/api/auth/me", headers=CSRF)
    workspace_id = str(me.json()["workspace_id"])
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                " trigger_type) VALUES (:id, :ws, :flow, 1, 'succeeded', 'api')"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id},
        )
        for index, (node_id, doc) in enumerate(outputs.items()):
            ref = f"ws/{workspace_id}/runs/{run_id}/steps/{node_id}/output.json"
            await store.put_json(ref, doc)
            await conn.execute(
                text(
                    "INSERT INTO run_steps (run_id, workspace_id, step_index, node_id,"
                    " node_type, status, output_ref)"
                    " VALUES (:run, :ws, :ix, :node, 'tamtree.if', 'succeeded', :ref)"
                ),
                {
                    "run": run_id,
                    "ws": workspace_id,
                    "ix": index,
                    "node": node_id,
                    "ref": ref,
                },
            )
    return run_id


async def test_run_code_resolves_against_the_run_the_editor_has_open(
    api: httpx.AsyncClient, store: InMemoryObjectStore, admin_engine: AsyncEngine
) -> None:
    """The reported failure, stated as a test: "I ran the flow, the If split
    3 and 2, I can see them, and the Code step cannot."

    It was exactly true — the endpoint took no run id at all, so a test resolved
    against pinned data whatever was on screen. With a run, each branch now
    holds what that branch actually routed, which is the one thing a pin cannot
    record."""
    resp = await api.post(
        "/api/flows", json={"name": "branch flow", "definition": BRANCH_FLOW}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    flow_id = str(resp.json()["id"])
    run_id = await _seed_run(
        api,
        store,
        admin_engine,
        flow_id,
        {
            "gate": {
                "true": [{"json": {"email": "kept@acme.io"}}],
                "false": [{"json": {"email": "dropped@acme.io"}}],
            }
        },
    )
    run = await _run(
        api,
        flow_id,
        language="python",
        code="items = []",
        input_data=[
            {"key": "on_true", "value": "{{ $node('gate', 'true').json['email'] }}"},
            {"key": "on_false", "value": "{{ $node('gate', 'false').json['email'] }}"},
        ],
        sample_items=[{"json": {}}],
        run_id=run_id,
    )
    assert run.status_code == 200, run.text
    body = run.json()
    # The split, not the pin's one answer for both branches.
    assert body["inputs"] == {"on_true": "kept@acme.io", "on_false": "dropped@acme.io"}


async def test_run_code_without_a_run_id_still_reads_the_pins(
    api: httpx.AsyncClient, store: InMemoryObjectStore, admin_engine: AsyncEngine
) -> None:
    """`run_id` is additive: omitted, the scope is built from pins exactly as
    before — which is what an editor tab left open across a deploy sends."""
    resp = await api.post(
        "/api/flows", json={"name": "branch flow", "definition": BRANCH_FLOW}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    flow_id = str(resp.json()["id"])
    await _seed_run(
        api,
        store,
        admin_engine,
        flow_id,
        {"gate": {"true": [{"json": {"email": "kept@acme.io"}}]}},
    )
    run = await _run(
        api,
        flow_id,
        language="python",
        code="items = []",
        input_data=[{"key": "on_true", "value": "{{ $node('gate', 'true').json['email'] }}"}],
        sample_items=[{"json": {}}],
    )
    assert run.status_code == 200, run.text
    # The pin's value, not the run's — no run was named.
    assert run.json()["inputs"] == {"on_true": "ada@acme.io"}


async def test_a_failed_run_still_reports_the_inputs(api: httpx.AsyncClient) -> None:
    # "What did `inputs['x']` actually hold" is the first question a KeyError or
    # a TypeError asks, so the answer must survive the failure that prompts it.
    flow_id = await _code_flow(api)
    resp = await _run(
        api,
        flow_id,
        language="python",
        code="raise ValueError('boom')",
        input_data=[{"key": "x", "value": 5}],
        sample_items=[{"json": {}}],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert body["inputs"] == {"x": 5}


async def test_a_node_with_no_input_rows_reports_none(api: httpx.AsyncClient) -> None:
    # Absent and empty read the same way in the card — say nothing — exactly as
    # `variables` already does.
    flow_id = await _code_flow(api)
    resp = await _run(api, flow_id, language="python", code="items = []")
    assert resp.status_code == 200, resp.text
    assert resp.json()["inputs"] == {}


async def test_a_flow_declaring_no_variables_reports_none(api: httpx.AsyncClient) -> None:
    flow_id = await _code_flow(api)
    resp = await _run(api, flow_id, language="python", code="items = []")
    assert resp.status_code == 200, resp.text
    assert resp.json()["variables"] == {}


async def test_run_code_reports_sanitized_error(api: httpx.AsyncClient) -> None:
    flow_id = await _code_flow(api)
    resp = await _run(api, flow_id, language="python", code="raise ValueError('boom')")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert "boom" in body["error"]
    assert "\x1b" not in body["error"]  # inert


async def test_run_code_kills_on_timeout(api: httpx.AsyncClient) -> None:
    flow_id = await _code_flow(api)
    resp = await _run(api, flow_id, language="python", code="while True:\n    pass", timeout_s=1)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert "timed out" in body["error"]


@pytest.mark.code_security
async def test_st_12_run_code_runs_on_hosted_profile(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    # Code execution is built in: the hosted profile runs it in the app's own
    # sandbox and never asks the App Runtime. Hosted still boots its App driver,
    # which needs edge ⑦ material; the files are read, not parsed.
    monkeypatch.setenv("TAMTREE_DEPLOYMENT_PROFILE", "hosted")
    for name in ("ca", "cert", "key"):
        path = tmp_path / f"{name}.pem"
        path.write_text(f"-----BEGIN {name.upper()}-----\n")
        monkeypatch.setenv(f"TAMTREE_APP_RUNTIME_{name.upper()}_FILE", str(path))
    flow_id = await _code_flow(api)
    resp = await _run(api, flow_id, language="python", code="items = items")
    assert resp.status_code == 200, resp.text


async def test_run_code_rate_limited(app: FastAPI, api: httpx.AsyncClient) -> None:
    flow_id = await _code_flow(api)

    class _AlwaysLimited:
        async def acquire(self, limits: Any) -> bool:
            raise RateLimited("rate_limited", "too many runs — slow down", retry_after_s=5)

        async def release(self, limits: Any) -> None:  # pragma: no cover - never taken
            return None

    app.state.rate_limiter = _AlwaysLimited()
    resp = await _run(api, flow_id, language="python", code="items = items")
    assert resp.status_code == 429, resp.text
    assert resp.json()["error"]["code"] == "rate_limited"


async def test_run_code_rejects_unknown_language(api: httpx.AsyncClient) -> None:
    flow_id = await _code_flow(api)
    resp = await _run(api, flow_id, language="ruby", code="items = items")
    assert resp.status_code == 422, resp.text


async def _set_policy(
    api: httpx.AsyncClient, engine: AsyncEngine, *, allow_full: bool, hosts: list[str]
) -> None:
    """Write the workspace's egress policy directly. There is no admin UI for it
    yet (the API surface is the next task), and the point of these tests is the
    enforcement path, not the CRUD."""
    from sqlalchemy import text

    me = await api.get("/api/auth/me", headers=CSRF)
    assert me.status_code == 200, me.text
    workspace_id = str(me.json()["workspace_id"])
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO code_egress_policies (workspace_id, allowed_hosts, allow_full) "
                "VALUES (:ws, :hosts, :full) ON CONFLICT (workspace_id) DO UPDATE "
                "SET allowed_hosts = :hosts, allow_full = :full"
            ),
            {"ws": workspace_id, "hosts": hosts, "full": allow_full},
        )


@pytest.mark.code_security
async def test_run_code_refuses_full_when_the_workspace_forbids_it(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    # Without this, Run Code would be a way to exercise egress the
    # workspace forbids on a saved flow.
    flow_id = await _code_flow(api)
    await _set_policy(api, admin_engine, allow_full=False, hosts=["example.com"])
    resp = await _run(api, flow_id, language="python", code="items = items", network="full")
    assert resp.status_code == 422, resp.text
    assert "full internet access" in resp.json()["error"]["message"]


@pytest.mark.code_security
async def test_run_code_refuses_a_host_outside_the_policy(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow_id = await _code_flow(api)
    await _set_policy(api, admin_engine, allow_full=False, hosts=["example.com"])
    resp = await _run(
        api,
        flow_id,
        language="python",
        code="items = items",
        network="allowlist",
        network_hosts=["evil.test"],
    )
    assert resp.status_code == 422, resp.text
    assert "evil.test" in resp.json()["error"]["message"]


@pytest.mark.code_security
async def test_run_code_allows_a_host_the_policy_permits(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    # The bound has to permit, or "refuse everything" would pass the two above.
    flow_id = await _code_flow(api)
    await _set_policy(api, admin_engine, allow_full=False, hosts=["example.com"])
    resp = await _run(
        api,
        flow_id,
        language="python",
        code="items = items",
        network="allowlist",
        network_hosts=["api.example.com"],
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is True


@pytest.mark.code_security
async def test_saving_a_flow_refuses_egress_beyond_the_policy(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    # Save time is where the author can actually fix it, so the bound is enforced
    # there too — not only on the Run Code path.
    await _set_policy(api, admin_engine, allow_full=False, hosts=["example.com"])
    definition = {
        **CODE_FLOW,
        "nodes": [
            CODE_FLOW["nodes"][0],
            {
                **CODE_FLOW["nodes"][1],
                "params": {**CODE_FLOW["nodes"][1]["params"], "network": "full"},
            },
        ],
    }
    resp = await api.post(
        "/api/flows", json={"name": "over-broad", "definition": definition}, headers=CSRF
    )
    assert resp.status_code == 422, resp.text
    assert "run" in resp.json()["error"]["message"]  # names the offending node


# --- Package sets --------------------------------------------------


def _flow_with_packages(packages: Any, *, language: str = "python") -> dict[str, Any]:
    node = {**CODE_FLOW["nodes"][1]}
    node["params"] = {**node["params"], "language": language, "packages": packages}
    return {**CODE_FLOW, "nodes": [CODE_FLOW["nodes"][0], node]}


async def _sets(api: httpx.AsyncClient, engine: AsyncEngine) -> list[Any]:
    from sqlalchemy import text

    me = await api.get("/api/auth/me", headers=CSRF)
    workspace_id = str(me.json()["workspace_id"])
    async with engine.begin() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT set_hash, language, spec, status FROM code_package_sets"
                    " WHERE workspace_id = :ws ORDER BY created_at"
                ),
                {"ws": workspace_id},
            )
        ).all()
    return list(rows)


async def test_saving_a_flow_creates_a_resolving_package_set(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    resp = await api.post(
        "/api/flows",
        json={"name": "with packages", "definition": _flow_with_packages([{"name": "requests"}])},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    rows = await _sets(api, admin_engine)
    assert len(rows) == 1
    assert rows[0].status == "resolving"  # nothing is ready until the job runs
    assert rows[0].spec == [{"name": "requests", "version": None}]


async def test_resaving_the_same_packages_does_not_create_a_second_set(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    # The property that makes the shared cache worth having: one closure, one
    # resolution, however many flows declare it.
    definition = _flow_with_packages([{"name": "requests", "version": "2.31.0"}])
    first = await api.post("/api/flows", json={"name": "a", "definition": definition}, headers=CSRF)
    assert first.status_code == 201, first.text
    second = await api.post(
        "/api/flows", json={"name": "b", "definition": definition}, headers=CSRF
    )
    assert second.status_code == 201, second.text
    assert len(await _sets(api, admin_engine)) == 1


async def test_changing_a_version_creates_a_new_set(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow = await api.post(
        "/api/flows",
        json={
            "name": "pinned",
            "definition": _flow_with_packages([{"name": "requests", "version": "2.31.0"}]),
        },
        headers=CSRF,
    )
    flow_id = flow.json()["id"]
    bumped = await api.put(
        f"/api/flows/{flow_id}",
        json={"definition": _flow_with_packages([{"name": "requests", "version": "2.32.0"}])},
        headers=CSRF,
    )
    assert bumped.status_code == 200, bumped.text
    # The old set survives: a flow version published against it must keep
    # resolving to the closure it was tested with.
    assert len(await _sets(api, admin_engine)) == 2


async def test_an_invalid_package_declaration_fails_the_save(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    resp = await api.post(
        "/api/flows",
        json={
            "name": "bad",
            "definition": _flow_with_packages([{"name": "requests", "version": "^2.0"}]),
        },
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text
    assert "exact version" in resp.json()["error"]["message"]
    # And nothing was written: validation runs before the set is ensured.
    assert await _sets(api, admin_engine) == []


async def test_a_flow_without_packages_creates_no_sets(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    resp = await api.post(
        "/api/flows", json={"name": "plain", "definition": CODE_FLOW}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    assert await _sets(api, admin_engine) == []


async def test_run_code_binds_vars_directly_as_the_variables_name(
    api: httpx.AsyncClient,
) -> None:
    """The editor's Run Code sees the same `variables` binding a real run does.

    Without this the one surface built for "try it and see" would answer
    `NameError` for code that works in production — the exact divergence
    `build_editor_scope` exists to prevent, one endpoint further along."""
    flow_id = await _vars_flow(api)
    resp = await _run(
        api,
        flow_id,
        language="python",
        code="items = [{'json': {'n': variables['retries']}}]",
        sample_items=[{"json": {}}],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True, body
    # No Input Data row anywhere: the name came from the declaration.
    assert body["items"] == [{"json": {"n": 3}}]
