"""Dispatch: skill create/edit and policy changes fire SkillScanWorkflow.

The gateway work is proven in test_skillscan_gateway; here we only assert the
API best-effort dispatch onto the tamtree-system client (a fake that records
starts), including the policy-change fan-out over non-quarantined versions."""

import uuid
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from temporalio.client import Client as TemporalClient

CSRF = {"X-Tamtree-Client": "studio"}

CLEAN_SKILL = "---\nname: hello-skill\ndescription: safe\n---\n\n# Hello\n\nDo helpful things.\n"
EDITED_SKILL = "---\nname: hello-skill\ndescription: safe v2\n---\n\n# Hello\n\nMore helpful.\n"


class _SpyTemporal:
    """temporal_system double: records SkillScanWorkflow dispatches."""

    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []

    async def start_workflow(self, run_fn: Any, arg: Any, *, id: str, task_queue: str) -> None:
        self.started.append({"arg": arg, "id": id, "task_queue": task_queue})


@pytest.fixture
def spy_temporal() -> _SpyTemporal:
    return _SpyTemporal()


@pytest.fixture
def ws_app(app_engine: AsyncEngine, spy_temporal: _SpyTemporal) -> FastAPI:
    return create_app(
        V1Deps(
            db=app_engine,
            registry=PluginRegistry(),
            workspace_id=str(uuid.uuid4()),
            temporal_system=cast(TemporalClient, spy_temporal),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="ws3-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Scan Dispatcher",
                "email": f"scan-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def test_skill_create_and_edit_dispatch_scan(
    api: httpx.AsyncClient, spy_temporal: _SpyTemporal
) -> None:
    create = await api.post("/api/skills", json={"content_md": CLEAN_SKILL}, headers=CSRF)
    assert create.status_code == 201, create.text
    version_id = create.json()["skill_version_id"]
    assert len(spy_temporal.started) == 1
    first = spy_temporal.started[0]
    assert first["arg"].skill_version_id == version_id
    assert first["task_queue"] == "tq-default"
    assert first["id"].startswith(f"skill-scan-{version_id}")

    skill_id = create.json()["id"]
    edit = await api.patch(
        f"/api/skills/{skill_id}", json={"content_md": EDITED_SKILL}, headers=CSRF
    )
    assert edit.status_code == 200, edit.text
    new_version_id = edit.json()["skill_version_id"]
    assert len(spy_temporal.started) == 2
    assert spy_temporal.started[1]["arg"].skill_version_id == new_version_id


async def test_policy_change_rescans_skills(
    api: httpx.AsyncClient, spy_temporal: _SpyTemporal
) -> None:
    create = await api.post("/api/skills", json={"content_md": CLEAN_SKILL}, headers=CSRF)
    assert create.status_code == 201, create.text
    version_id = create.json()["skill_version_id"]
    spy_temporal.started.clear()

    policy = await api.post(
        "/api/policies",
        json={"name": "no-secrets", "content_md": "Do not leak.", "enforcement": "advisory"},
        headers=CSRF,
    )
    assert policy.status_code == 201, policy.text
    dispatched = {call["arg"].skill_version_id for call in spy_temporal.started}
    assert version_id in dispatched

    spy_temporal.started.clear()
    policy_id = policy.json()["id"]
    edit = await api.patch(
        f"/api/policies/{policy_id}", json={"content_md": "Do not leak secrets."}, headers=CSRF
    )
    assert edit.status_code == 200, edit.text
    assert version_id in {call["arg"].skill_version_id for call in spy_temporal.started}
