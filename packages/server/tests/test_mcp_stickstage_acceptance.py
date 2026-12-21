"""Tamtree MCP (overview 6.3): the
YouTube-channel scenario's no-spend half, driven through `/v1/mcp` against the
production StickStage export.

Opt-in: set `TAMTREE_STICKSTAGE_ZIP` to the export's path. The package is not
committed here: it is a production export and names production resources.

What it proves, in the agent's own tool calls:

1. `templates_install` lands the 15-step flow as a draft (version 0), and every
   credential slot with no binding comes back as a studio setup link.
2. `flows_update_node` makes the scenario's two edits (Milo's voice; YouTube
   uploads unlisted) without re-sending the 900-line definition, and the
   embedded Code steps come through byte-identical.
3. `flows_test_run` on the draft is a dry run: every step that would upload,
   post, render or call a paid API plans as `dry_run` (or `blocked`), never
   `live`. Nothing reaches YouTube, Instagram, Facebook, Lambda or OpenRouter.
4. The agent sees `approvals_list` and has no tool that decides one.
"""

from __future__ import annotations

import base64
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

from .test_mcp_authoring import CSRF, PRESET, PUBLIC_URL, Owner, _call, _mcp_result

ZIP = os.environ.get("TAMTREE_STICKSTAGE_ZIP", "")
pytestmark = pytest.mark.skipif(
    not ZIP or not Path(ZIP).is_file(), reason="set TAMTREE_STICKSTAGE_ZIP to the export"
)

PUBLISHING_STEPS = {"upload_youtube", "upload_reel_1", "upload_reel_2"}
PAID_STEPS = {"voice", "render", "s3_put_object_1"}


@pytest.fixture(scope="module")
async def temporal_env() -> AsyncIterator[WorkflowEnvironment]:
    env = await WorkflowEnvironment.start_local(data_converter=pydantic_data_converter)
    try:
        yield env
    finally:
        await env.shutdown()


@pytest.fixture
def app(
    app_engine: AsyncEngine, temporal_env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch
) -> FastAPI:
    monkeypatch.setenv("TAMTREE_PUBLIC_URL", PUBLIC_URL)
    crypto = EnvelopeCrypto(b"\x03" * 32)
    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=crypto,
            temporal=temporal_env.client,
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="stickstage-acceptance-0123456789abcd"),
        cors_origin=PUBLIC_URL,
    )


@pytest.fixture
async def owner(app: FastAPI) -> AsyncIterator[Owner]:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as studio,
        httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as v1,
    ):
        register = await studio.post(
            "/api/auth/register",
            json={
                "name": "Channel Owner",
                "email": f"stickstage-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        me = (await studio.get("/api/auth/me")).json()
        yield Owner(studio, v1, str(register.json()["workspace_id"]), str(me["id"]))


def _ok(result: dict[str, Any]) -> dict[str, Any]:
    assert not result.get("isError"), result["content"][0]["text"]
    structured: dict[str, Any] = result["structuredContent"]
    return structured


async def test_stickstage_scenario_over_mcp(app: FastAPI, owner: Owner) -> None:
    key = (await owner.mint([*PRESET, "read:assets"], expires_in_days=30))["key"]
    package = base64.b64encode(Path(ZIP).read_bytes()).decode()

    # A fresh instance has none of the five credentials: nothing is installed,
    # and each slot comes back with a studio link for the person.
    first = _ok(await _call(app, key, "templates_install", data_base64=package))
    assert first["installed"] is False and first["flows"] == {}
    needs = {need["slot"]: need for need in first["needs_credentials"]}
    assert set(needs) == {"api-key", "aws-role", "aws-role-2", "youtube-oauth", "meta-system-user"}
    assert "/credentials/new?type=youtube_oauth" in needs["youtube-oauth"]["setup_url"]

    # The person finishes each link in the studio (stand-in values here).
    filled = {
        "api-key": ("api_key", {"api_key": "Bearer sk-or-acceptance"}),
        "aws-role": ("aws_role", {"role_arn": "arn:aws:iam::123456789012:role/render"}),
        "aws-role-2": ("aws_role", {"role_arn": "arn:aws:iam::123456789012:role/upload"}),
        "youtube-oauth": ("youtube_oauth", {"client_id": "cid", "client_secret": "csecret"}),
        "meta-system-user": ("meta_system_user", {"token": "meta-token", "page_id": "42"}),
    }
    bindings: dict[str, str] = {}
    for slot, (type_, data) in filled.items():
        made = await owner.studio.post(
            "/api/credentials", json={"name": slot, "type": type_, "data": data}, headers=CSRF
        )
        assert made.status_code == 201, made.text
        bindings[slot] = made.json()["id"]
    profile = await owner.studio.post(
        "/api/models",
        json={
            "name": "openrouter-minimax",
            "provider": "openrouter",
            "model": "minimax/minimax-m1",
            "api_key": "sk-or-model-acceptance",
        },
        headers=CSRF,
    )
    assert profile.status_code == 201, profile.text
    models = {"openrouter-minimax": profile.json()["id"]}

    install_args: dict[str, Any] = {
        "data_base64": package,
        "bindings": bindings,
        "models": models,
    }
    attempt = await _call(app, key, "templates_install", **install_args)
    if attempt.get("isError"):
        # The package reaches YouTube/Meta/AWS with credentials: consent first.
        assert "grants_not_acknowledged" in attempt["content"][0]["text"], attempt
        attempt = await _call(
            app, key, "templates_install", **install_args, acknowledged_grants=True
        )
    installed = _ok(attempt)
    assert installed["installed"] is True and installed["needs_credentials"] == []
    (flow_id,) = installed["flows"].values()

    draft = _ok(await _call(app, key, "flows_get", flow_id=flow_id))
    assert draft["active_version"] is None and draft["flow"]["version"] == 0
    before = {node["id"]: node for node in draft["definition"]["nodes"]}
    assert len(before) == 15

    voice = _ok(
        await _call(
            app,
            key,
            "flows_update_node",
            flow_id=flow_id,
            node_id="settings",
            base_revision_id=draft["revision_id"],
            params_patch={"fields": {"milo_voice": "en-US-Warm:MAI-Voice-2.1-Flash"}},
        )
    )
    fields = voice["node"]["params"]["fields"]
    assert fields["milo_voice"] == "en-US-Warm:MAI-Voice-2.1-Flash"
    assert fields["june_voice"] == before["settings"]["params"]["fields"]["june_voice"]
    unlisted = _ok(
        await _call(
            app,
            key,
            "flows_update_node",
            flow_id=flow_id,
            node_id="upload_youtube",
            base_revision_id=voice["revision_id"],
            params_patch={"privacy_status": "unlisted"},
        )
    )
    assert unlisted["node"]["params"]["privacy_status"] == "unlisted"

    after = _ok(await _call(app, key, "flows_get", flow_id=flow_id))
    nodes = {node["id"]: node for node in after["definition"]["nodes"]}
    for code_step in ("lines", "render_input"):
        assert nodes[code_step] == before[code_step], f"{code_step} changed"
    assert after["flow"]["version"] == 0  # still never published

    test = await _call(
        app,
        key,
        "flows_test_run",
        flow_id=flow_id,
        input={"topic": "Milo buys a plant", "description": "It judges him."},
    )
    started = _ok(test)
    assert started["status"] == "queued"
    plan = {step["node_id"]: step for step in started["plan"]}
    for step_id in PUBLISHING_STEPS | PAID_STEPS:
        assert plan[step_id]["side_effecting"] is True, step_id
        assert plan[step_id]["mode"] in {"dry_run", "blocked"}, plan[step_id]
    assert not [step for step in plan.values() if step["mode"] == "live"]

    tools = {t["name"] for t in (await _mcp_result(app, key, "tools/list"))["tools"]}
    assert "approvals_list" in tools
    assert not any("approv" in name and name != "approvals_list" for name in tools)
    assert "flows_publish" not in tools
    assert _ok(await _call(app, key, "approvals_list"))["items"] == []
    assert _ok(await _call(app, key, "assets_list", tag=["stickstage"]))["items"] == []
