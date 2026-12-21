"""Ask's read-only workspace tools: who may call them, and what they show."""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_ai.tools.runtime import CompositeToolRuntime, run_id_from_tool_key, tool_call_key
from tamtree_plugin_sdk.tools import ToolLimits, ToolResult, ToolSpec
from tamtree_server.agents.resolver import PostgresAgentResolver
from tamtree_server.ask.tools import (
    ASK_TOOL_IDS,
    ENTRYPOINTS,
    REFUSED,
    AskWorkspaceRuntime,
    ask_tool_spec,
)

_LIMITS = ToolLimits()


async def _workspace(admin: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
    return ws


async def _flow(admin: AsyncEngine, ws: str, name: str, *, ask: bool = False) -> str:
    flow_id = str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                " draft_definition, owner_kind)"
                " VALUES (:id, :ws, :name, 'crew', 'crew', CAST(:d AS jsonb), :owner)"
            ),
            {
                "id": flow_id,
                "ws": ws,
                "name": name,
                "d": json.dumps({"nodes": [], "connections": []}),
                "owner": "assistant" if ask else None,
            },
        )
    return flow_id


async def _run(
    admin: AsyncEngine,
    ws: str,
    flow_id: str,
    *,
    status: str = "succeeded",
    error: dict[str, str] | None = None,
    end_user: bool = False,
    hours_ago: float = 0,
) -> str:
    run_id = str(uuid.uuid4())
    async with admin.begin() as conn:
        end_user_id = None
        if end_user:
            end_user_id = str(uuid.uuid4())
            await conn.execute(
                text(
                    "INSERT INTO end_users (id, workspace_id, display_name) VALUES (:id, :ws, :ref)"
                ),
                {"id": end_user_id, "ws": ws, "ref": "Visitor"},
            )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                " trigger_type, error, end_user_id, created_at, completed_at)"
                " VALUES (:id, :ws, :flow, 0, :status, 'api', CAST(:error AS jsonb), :eu,"
                " now() - make_interval(hours => :h), now() - make_interval(hours => :h))"
            ),
            {
                "id": run_id,
                "ws": ws,
                "flow": flow_id,
                "status": status,
                "error": json.dumps(error) if error else None,
                "eu": end_user_id,
                "h": hours_ago,
            },
        )
    return run_id


def _runtime(engine: AsyncEngine) -> CompositeToolRuntime:
    runtime = AskWorkspaceRuntime(engine=engine, public_url="https://studio.example/")
    return CompositeToolRuntime(native_runtimes=dict.fromkeys(ENTRYPOINTS, runtime))


async def _call(
    engine: AsyncEngine,
    ws: str,
    tool_id: str,
    *,
    run_id: str | None,
    args: dict[str, Any] | None = None,
) -> ToolResult:
    spec = ToolSpec.model_validate(ask_tool_spec(tool_id))
    key = tool_call_key(run_id, "", 1, "call-1") if run_id else None
    return await _runtime(engine).execute(
        spec, args or {}, workspace_id=ws, idempotency_key=key, limits=_LIMITS
    )


def _out(result: ToolResult) -> dict[str, Any]:
    assert result.ok and isinstance(result.output, dict), result.error
    return result.output


def test_the_run_comes_from_the_call_key() -> None:
    run = str(uuid.uuid4())
    assert run_id_from_tool_key(tool_call_key(run, "m-research:", 3, "call-9")) == run
    assert run_id_from_tool_key(None) is None
    assert run_id_from_tool_key("not-a-run:1:x") is None


async def test_only_an_ask_run_may_read_the_workspace(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    ask_flow = await _flow(admin_engine, ws, "Ask assistant u-1", ask=True)
    other = await _flow(admin_engine, ws, "Support bot")
    ask_run = await _run(admin_engine, ws, ask_flow, status="running")
    other_run = await _run(admin_engine, ws, other, status="running")

    allowed = await _call(engine_role_engine, ws, "ask_workspace_overview", run_id=ask_run)
    assert allowed.ok, allowed.error

    # A crew someone wrote by hand that lists the ids gets nothing.
    for run_id in (other_run, None, str(uuid.uuid4())):
        refused = await _call(engine_role_engine, ws, "ask_needs_attention", run_id=run_id)
        assert (refused.ok, refused.error) == (False, REFUSED)

    # Nor does an Ask flow reached by an end user.
    outside = await _run(admin_engine, ws, ask_flow, status="running", end_user=True)
    refused = await _call(engine_role_engine, ws, "ask_recent_runs", run_id=outside)
    assert refused.error == REFUSED

    # Another workspace's run does not open this one.
    elsewhere = await _workspace(admin_engine)
    refused = await _call(engine_role_engine, elsewhere, "ask_workspace_overview", run_id=ask_run)
    assert refused.error == REFUSED


async def test_attention_lists_waiting_and_recent_failures_but_not_ask_runs(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    ask_flow = await _flow(admin_engine, ws, "Ask assistant u-1", ask=True)
    billing = await _flow(admin_engine, ws, "Billing sync")
    ask_run = await _run(admin_engine, ws, ask_flow, status="running")
    waiting = await _run(admin_engine, ws, billing, status="awaiting_human")
    failed = await _run(
        admin_engine,
        ws,
        billing,
        status="failed",
        error={"code": "model_auth", "message": "The model key was rejected."},
        hours_ago=2,
    )
    await _run(admin_engine, ws, billing, status="failed", hours_ago=30)  # too old
    await _run(admin_engine, ws, ask_flow, status="failed", hours_ago=1)  # someone's Ask chat

    result = await _call(engine_role_engine, ws, "ask_needs_attention", run_id=ask_run)
    assert result.ok, result.error
    out = _out(result)
    assert [item["run_id"] for item in out["waiting"]] == [waiting]
    assert [item["run_id"] for item in out["failed"]] == [failed]
    assert out["failed"][0]["error"] == "model_auth: The model key was rejected."
    assert out["failed"][0]["workflow"] == "Billing sync"
    assert out["failed"][0]["link"] == f"https://studio.example/runs/{failed}"
    assert (out["waiting_on_a_person"], out["failed_last_24_hours"]) == (1, 1)

    overview = await _call(engine_role_engine, ws, "ask_workspace_overview", run_id=ask_run)
    assert _out(overview)["workflows"] == {"total": 1, "published": 0}
    assert _out(overview)["runs_last_7_days"] == {"awaiting_human": 1, "failed": 2}

    recent = await _call(
        engine_role_engine, ws, "ask_recent_runs", run_id=ask_run, args={"status": "failed"}
    )
    assert _out(recent)["runs"][0]["run_id"] == failed
    assert all(run["workflow"] == "Billing sync" for run in _out(recent)["runs"])
    bad = await _call(
        engine_role_engine, ws, "ask_recent_runs", run_id=ask_run, args={"status": "lost"}
    )
    assert not bad.ok and "status must be one of" in (bad.error or "")

    details = await _call(
        engine_role_engine,
        ws,
        "ask_run_details",
        run_id=ask_run,
        args={"run_id": f"/runs/{failed}"},
    )
    assert details.ok, details.error
    assert (_out(details)["status"], _out(details)["error"]) == (
        "failed",
        "model_auth: The model key was rejected.",
    )
    hidden = await _call(
        engine_role_engine, ws, "ask_run_details", run_id=ask_run, args={"run_id": ask_run}
    )
    assert not hidden.ok and "no run" in (hidden.error or "")


async def test_the_resolver_makes_the_ask_specs_beside_catalog_tools(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    specs = await PostgresAgentResolver(engine_role_engine).resolve_tools(
        ws, [str(uuid.uuid4()), *ASK_TOOL_IDS, "ask_needs_attention", "made_up"]
    )
    assert [spec["id"] for spec in specs] == list(ASK_TOOL_IDS)
    assert all(spec["untrusted_source"] and not spec["side_effecting"] for spec in specs)
    assert {spec["entrypoint"] for spec in specs} == set(ENTRYPOINTS)
