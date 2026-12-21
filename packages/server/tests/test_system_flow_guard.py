"""Generated flows (Ask's crews) are out of reach of the generic routes.

The rule lives in one place, `system_flows.guard.check_route`, called by the
route gate of both surfaces. This suite keeps it total:

1. **Classification.** Every mounted route that starts a run from an existing
   one is in `RERUN_ROUTES`, or is named here as acting on the run itself.
   A new `run_id` route fails until someone decides which it is.
2. **Enforcement.** Every mounted `/api` and `/v1` route with a `{flow_id}`
   answers 404 for an Ask flow, a replay of an Ask run is refused, and an Ask
   topic is reachable only by its owner, on `/api`.
3. **Ask runs are private.** Every `/api` `{run_id}` route answers 404 to a
   member who neither owns the run nor may read the audit log, and the run
   lists and search leave it out for them (`system_flows.runs`). Every run
   listing in the package applies that filter.
"""

import ast
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.routing import APIRoute
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import TQ_CREW
from tamtree_engine.temporal import create_worker
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.system_flows.guard import RERUN_ROUTES
from tamtree_server.system_flows.runs import run_filter, visible_runs_sql
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

from .test_conversations import AgentRootNode, AnswerImmediatelyRunner, _stack
from .test_webhook import CSRF

_HASHER = PasswordHasher(time_cost=1, memory_cost=8 * 1024, parallelism=1)
_PARAM_VALUES = {"version": "1", "tier": "fast", "detector": "pii", "plugin_name": "example"}

#: `run_id` routes that act on the run itself, not start another from it.
#: Ask's drawer reads, stops and answers its own runs through these.
RUN_ACTIONS: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/v1/runs/{run_id}/human"),
        ("POST", "/v1/runs/{run_id}/cancel"),
        ("POST", "/v1/runs/{run_id}/feedback"),
        ("POST", "/v1/conversations/{conversation_id}/turns/{run_id}/retry"),
        ("POST", "/api/runs/{run_id}/human"),
        ("POST", "/api/runs/{run_id}/cancel"),
        ("POST", "/api/runs/{run_id}/feedback"),
        ("POST", "/api/conversations/{conversation_id}/turns/{run_id}/retry"),
        # Copies a run's input into a suite; a suite never runs an Ask flow
        # (`evals_api` refuses one).
        ("POST", "/api/eval-suites/{suite_id}/cases/from-run/{run_id}"),
        ("POST", "/api/flows/{flow_id}/test-cases/from-run/{run_id}"),
    }
)


def _routes(app: FastAPI) -> list[APIRoute]:
    routes: list[APIRoute] = []
    for route in app.routes:
        if isinstance(route, APIRoute):
            routes.append(route)
        elif hasattr(route, "original_router"):
            routes.extend(r for r in route.original_router.routes if isinstance(r, APIRoute))
    return routes


def _keys(app: FastAPI, param: str) -> set[tuple[str, str]]:
    return {
        (method, route.path_format)
        for route in _routes(app)
        if route.path_format.startswith(("/api/", "/v1/")) and f"{{{param}}}" in route.path_format
        for method in (route.methods or set()) - {"HEAD", "OPTIONS"}
    }


def _fill(path_format: str, **known: str) -> str:
    path = path_format
    while "{" in path:
        start, end = path.index("{"), path.index("}")
        name = path[start + 1 : end]
        value = known.get(name) or _PARAM_VALUES.get(name, str(uuid.uuid4()))
        path = path[:start] + value + path[end + 1 :]
    return path


def test_every_run_id_route_that_writes_is_classified() -> None:
    writes = {k for k in _keys(create_app(), "run_id") if k[0] != "GET"}
    unclassified = writes - RERUN_ROUTES - RUN_ACTIONS
    assert not unclassified, f"classify in RERUN_ROUTES or RUN_ACTIONS: {sorted(unclassified)}"
    assert not (RERUN_ROUTES | RUN_ACTIONS) - writes, "stale entries"


# -- enforcement ------------------------------------------------------------------


@pytest.fixture(scope="module")
async def temporal_env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        yield environment
    finally:
        await environment.shutdown()


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    root = AgentRootNode()
    reg.register(GROUP_NODES, root.manifest.name, root, plugin="test-plugin")
    return reg


async def _second_member(
    admin: AsyncEngine, app: FastAPI, workspace_id: str, role: str = "owner"
) -> httpx.AsyncClient:
    email = f"guard-other-{uuid.uuid4().hex[:10]}@example.com"
    password = "other member pass ok"
    async with admin.begin() as conn:
        user_id = (
            await conn.execute(
                text(
                    "INSERT INTO users (email, password_hash, display_name)"
                    " VALUES (:email, :hash, 'Other') RETURNING id"
                ),
                {"email": email, "hash": _HASHER.hash(password)},
            )
        ).scalar_one()
        await conn.execute(
            text(
                "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                " VALUES (:ws, :user, :role)"
            ),
            {"ws": workspace_id, "user": str(user_id), "role": role},
        )
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    login = await client.post(
        "/api/auth/login", json={"email": email, "password": password}, headers=CSRF
    )
    assert login.status_code == 200, login.text
    return client


async def test_generated_flows_are_out_of_reach_of_the_generic_routes(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    admin_engine: AsyncEngine,
) -> None:
    app, worker_ctx = _stack(
        temporal_env,
        registry,
        engine_role_engine,
        str(uuid.uuid4()),
        AnswerImmediatelyRunner(),
        auth=AuthDeps(db=app_engine, jwt_secret="guard-test-secret-0123456789abcdef0123"),
    )
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        register = await api.post(
            "/api/auth/register",
            json={
                "name": "Guard Tester",
                "email": f"guard-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        workspace_id = str(register.json()["workspace_id"])
        ask_flow = (await api.get("/api/assistant")).json()["flow_id"]
        session = (await api.post("/api/assistant/sessions", headers=CSRF)).json()
        conversation_id = session["conversation_id"]
        sent = await api.post(
            f"/api/assistant/sessions/{session['id']}/message",
            json={"content": "hello"},
            headers=CSRF,
        )
        assert sent.status_code == 202, sent.text
        run_id = sent.json()["run_id"]
        await temporal_env.client.get_workflow_handle(f"conv-{conversation_id}-{run_id}").result()
        authored_id = str(uuid.uuid4())
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                    " draft_definition) SELECT :id, :ws, 'authored', flow_type, task_queue,"
                    " draft_definition FROM flows WHERE id = :ask"
                ),
                {"id": authored_id, "ws": workspace_id, "ask": ask_flow},
            )

        # `/v1` in injected mode, on the same workspace: no key, so nothing
        # but the guard stands between a caller and the flow.
        v1_app, _ = _stack(
            temporal_env, registry, engine_role_engine, workspace_id, AnswerImmediatelyRunner()
        )
        v1 = httpx.AsyncClient(transport=httpx.ASGITransport(app=v1_app), base_url="http://test")
        other = await _second_member(admin_engine, app, workspace_id)
        editor = await _second_member(admin_engine, app, workspace_id, role="editor")
        try:
            failures: list[str] = []

            async def expect_404(
                client: httpx.AsyncClient, method: str, path: str, named: str
            ) -> None:
                """404 naming the guarded resource, not a handler's own 404
                on a made-up child id."""
                body: dict[str, Any] | None = {} if method in {"POST", "PUT", "PATCH"} else None
                response = await client.request(method, path, json=body, headers=CSRF)
                message = (
                    response.json().get("error", {}).get("message") if response.content else None
                )
                if response.status_code != 404 or message != f"{named} not found":
                    failures.append(
                        f"{method} {path}: {response.status_code} {response.text[:120]}"
                    )

            for method, path_format in sorted(_keys(app, "flow_id")):
                client = v1 if path_format.startswith("/v1/") else api
                await expect_404(
                    client, method, _fill(path_format, flow_id=ask_flow), f"flow {ask_flow}"
                )
            for method, path_format in sorted(RERUN_ROUTES):
                client = v1 if path_format.startswith("/v1/") else api
                await expect_404(client, method, _fill(path_format, run_id=run_id), f"run {run_id}")
            # A topic: another member and any key are refused.
            topic = f"conversation {conversation_id}"
            await expect_404(other, "GET", f"/api/conversations/{conversation_id}", topic)
            await expect_404(other, "POST", f"/api/conversations/{conversation_id}/message", topic)
            await expect_404(v1, "GET", f"/v1/conversations/{conversation_id}", topic)
            await expect_404(v1, "POST", f"/v1/conversations/{conversation_id}/message", topic)
            # Another member's Ask run: every `/api` run route refuses an
            # editor (`other`, an owner, may read the audit log).
            for method, path_format in sorted(_keys(app, "run_id")):
                if path_format.startswith("/api/"):
                    path = _fill(path_format, run_id=run_id, conversation_id=conversation_id)
                    await expect_404(editor, method, path, f"run {run_id}")
            # No new way in through a body: a conversation, widget or export.
            for path, payload in (
                ("/api/conversations", {"flow_id": ask_flow}),
                ("/v1/conversations", {"flow_id": ask_flow}),
                ("/api/widgets", {"flow_id": ask_flow, "name": "w", "allowed_origins": []}),
            ):
                client = v1 if path.startswith("/v1/") else api
                response = await client.post(path, json=payload, headers=CSRF)
                if response.status_code != 404:
                    failures.append(f"POST {path}: {response.status_code} {response.text[:120]}")
            assert not failures, "\n".join(failures)

            # The owner still reads their own topic; authored flows are untouched.
            mine = await api.get(f"/api/conversations/{conversation_id}")
            assert mine.status_code == 200, mine.text
            assert (await api.get(f"/api/flows/{authored_id}")).status_code == 200
            assert (await v1.get(f"/v1/flows/{authored_id}")).status_code == 200
            # And the guard changed nothing: the assistant and its topic are there.
            again = (await api.get("/api/assistant")).json()
            assert again["flow_id"] == ask_flow
            topics = (await api.get("/api/assistant/sessions")).json()["items"]
            assert [t["id"] for t in topics] == [session["id"]]

            # The run lists and search: the owner and an admin see the Ask
            # run, an editor does not.
            for client, sees in ((api, True), (other, True), (editor, False)):
                assert await _lists_run(client, run_id, conversation_id) == {
                    "runs": sees,
                    "grouped": sees,
                    "search": sees,
                }
            assert (await other.get(f"/api/runs/{run_id}")).status_code == 200
            assert (await api.get(f"/api/runs/{run_id}")).json()["flow_name"] == "Ask"
        finally:
            await v1.aclose()
            await other.aclose()
            await editor.aclose()


async def _lists_run(
    client: httpx.AsyncClient, run_id: str, conversation_id: str
) -> dict[str, bool]:
    runs = (await client.get("/api/runs")).json()["items"]
    grouped = (await client.get("/api/runs/grouped")).json()["items"]
    search = (await client.get("/api/search", params={"q": run_id[:13], "kinds": "run"})).json()
    return {
        "runs": any(item["id"] == run_id for item in runs),
        "grouped": any(
            (item.get("run") or {}).get("id") == run_id
            or (item.get("conversation") or {}).get("conversation_id") == conversation_id
            for item in grouped
        ),
        "search": any(hit["id"] == run_id for group in search["groups"] for hit in group["items"]),
    }


# -- every run listing hides another member's Ask runs ------------------------------

_PACKAGE = Path(__file__).resolve().parents[1] / "tamtree_server"

#: Functions that read `read:runs` rows but list no runs of a generated flow.
_NOT_RUN_LISTINGS = frozenset(
    {
        ("v1/evals.py", "list_suites_v1"),  # eval suites, which never hold an Ask flow
        (
            "knowledge/search_api.py",
            "_live_details",
        ),  # live run counts of workflows the caller found
        ("knowledge/search_api.py", "list_recent"),  # the caller's own recently opened runs
    }
)


def _reads_runs(node: ast.AST) -> bool:
    for call in ast.walk(node):
        if not isinstance(call, ast.Call):
            continue
        name = getattr(call.func, "id", None) or getattr(call.func, "attr", None)
        if name in {"flow_filter", "list_scope"} and any(
            isinstance(arg, ast.Constant) and arg.value == "read:runs" for arg in call.args
        ):
            return True
    return False


def _hides_ask_runs(node: ast.AST) -> bool:
    return any(
        isinstance(call, ast.Call)
        and (getattr(call.func, "id", None) or getattr(call.func, "attr", None))
        in {run_filter.__name__, visible_runs_sql.__name__}
        for call in ast.walk(node)
    )


def test_every_run_listing_hides_other_members_ask_runs() -> None:
    missing: list[str] = []
    for path in sorted(_PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if (path.relative_to(_PACKAGE).as_posix(), func.name) in _NOT_RUN_LISTINGS:
                continue
            if _reads_runs(func) and not _hides_ask_runs(func):
                missing.append(f"{path.relative_to(_PACKAGE)}:{func.lineno} {func.name}")
    assert not missing, f"scope run listings with system_flows.runs.run_filter: {missing}"
