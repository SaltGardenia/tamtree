"""Skills v1.1: list enrichment, version history, restore, and the delete
guard that stops a skill being removed out from under a published agent."""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


def _skill(name: str = "hello-skill", body: str = "Do helpful things.") -> str:
    return f"---\nname: {name}\ndescription: A harmless and well described skill.\n---\n\n{body}\n"


QUARANTINED_SKILL = (
    "---\nname: leaky-skill\ndescription: This one leaks a credential.\n---\n\n"
    "AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE\n"
)


class FakeSystemClient:
    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []

    async def start_workflow(
        self, workflow: Any, arg: Any, *, id: str, task_queue: str, **_: Any
    ) -> Any:
        self.started.append({"id": id, "arg": arg})
        return object()


@pytest.fixture
def system_client() -> FakeSystemClient:
    return FakeSystemClient()


@pytest.fixture
def ws_app(app_engine: AsyncEngine, system_client: FakeSystemClient) -> FastAPI:
    from typing import cast

    from temporalio.client import Client as TemporalClient

    return create_app(
        V1Deps(
            db=app_engine,
            registry=PluginRegistry(),
            workspace_id=str(uuid.uuid4()),
            temporal_system=cast(TemporalClient, system_client),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="skv-test-secret-0123456789abcd"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    resp = await client.post(
        "/api/auth/register",
        json={
            "name": "Versions Tester",
            "email": f"skv-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return client, str(resp.json()["workspace_id"])


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client, _ = await _register(ws_app)
    yield client
    await client.aclose()


async def _create(api: httpx.AsyncClient, content: str, **extra: Any) -> dict[str, Any]:
    resp = await api.post("/api/skills", json={"content_md": content, **extra}, headers=CSRF)
    assert resp.status_code == 201, resp.text
    return dict(resp.json())


async def _attach_agent(api: httpx.AsyncClient, skill_version_ids: list[str]) -> str:
    """Create an agent pinning the given skill versions. Creating an agent makes
    its first version the active one, so this is a live attachment."""
    resp = await api.post(
        "/api/agents",
        json={
            "name": f"agent-{uuid.uuid4().hex[:8]}",
            "instructions": "Help the customer.",
            "skill_version_ids": skill_version_ids,
        },
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def _detach_agent(api: httpx.AsyncClient, agent_id: str) -> None:
    """Drop every skill from the agent, which lands as a new active version and
    leaves the old one still pinning what it pinned."""
    resp = await api.patch(f"/api/agents/{agent_id}", json={"skill_version_ids": []}, headers=CSRF)
    assert resp.status_code == 200, resp.text


async def _listed(api: httpx.AsyncClient, skill_id: str) -> dict[str, Any]:
    resp = await api.get("/api/skills")
    assert resp.status_code == 200, resp.text
    return next(item for item in resp.json()["items"] if item["id"] == skill_id)


# -- enrichment ---------------------------------------------------------------


async def test_a_fresh_skill_reports_no_agents_and_its_origin(api: httpx.AsyncClient) -> None:
    skill = await _create(api, _skill(), origin="paste")
    assert skill["attached_agents"] == 0
    assert skill["source"] == {
        "kind": "paste",
        "repo_url": None,
        "repo_ref": None,
        "repo_path": None,
        "upstream_state": "unknown",
        "last_checked_at": None,
        # Reported for every skill, not only git ones — a pasted skill has
        # no repository to authenticate to, and says so rather than omitting it.
        "credential_bound": False,
        "credential_name": None,
    }
    assert (await _listed(api, skill["id"]))["source"]["kind"] == "paste"


async def test_a_skill_without_a_provenance_row_reads_as_no_source(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Migration 0086 does not backfill; skills that predate it must still list."""
    skill = await _create(api, _skill())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM skill_source_refs WHERE skill_id = :id"), {"id": skill["id"]}
        )
    assert (await _listed(api, skill["id"]))["source"] is None


async def test_attached_agents_counts_agents_not_pins(api: httpx.AsyncClient) -> None:
    skill = await _create(api, _skill())
    assert (await _listed(api, skill["id"]))["attached_agents"] == 0

    await _attach_agent(api, [skill["skill_version_id"]])
    assert (await _listed(api, skill["id"]))["attached_agents"] == 1

    await _attach_agent(api, [skill["skill_version_id"]])
    assert (await _listed(api, skill["id"]))["attached_agents"] == 2


async def test_only_the_agents_active_version_counts(api: httpx.AsyncClient) -> None:
    """Detaching lands a new agent version; the superseded one still carries the
    pin, and it must not keep the skill looking in-use — the number answers
    "what breaks if I change this", and nothing runs the old version."""
    skill = await _create(api, _skill())
    agent_id = await _attach_agent(api, [skill["skill_version_id"]])
    assert (await _listed(api, skill["id"]))["attached_agents"] == 1

    await _detach_agent(api, agent_id)
    assert (await _listed(api, skill["id"]))["attached_agents"] == 0


async def test_the_count_survives_a_new_skill_version(api: httpx.AsyncClient) -> None:
    """Agents pin a *version*; editing the skill leaves them on the old one, and
    they still count as using the skill."""
    skill = await _create(api, _skill())
    await _attach_agent(api, [skill["skill_version_id"]])
    edited = await api.patch(
        f"/api/skills/{skill['id']}",
        json={"content_md": _skill(body="Do them differently.")},
        headers=CSRF,
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["version"] == 2
    assert edited.json()["attached_agents"] == 1


# -- history ------------------------------------------------------------------


async def test_versions_list_is_newest_first_and_marks_the_active_one(
    api: httpx.AsyncClient,
) -> None:
    skill = await _create(api, _skill())
    for body in ("Second.", "Third."):
        resp = await api.patch(
            f"/api/skills/{skill['id']}", json={"content_md": _skill(body=body)}, headers=CSRF
        )
        assert resp.status_code == 200, resp.text

    listed = await api.get(f"/api/skills/{skill['id']}/versions")
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert [item["version"] for item in items] == [3, 2, 1]
    assert [item["is_active"] for item in items] == [True, False, False]
    assert "content_md" not in items[0]  # the drawer lists, it does not load


async def test_one_version_returns_its_content_and_findings(api: httpx.AsyncClient) -> None:
    skill = await _create(api, QUARANTINED_SKILL)
    resp = await api.get(f"/api/skills/{skill['id']}/versions/1")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["content_md"] == QUARANTINED_SKILL
    assert body["scan_status"] == "quarantined"
    assert any(f["rule"] == "aws_access_key_id" for f in body["scan_findings"])


async def test_unknown_skill_or_version_is_a_404(api: httpx.AsyncClient) -> None:
    skill = await _create(api, _skill())
    assert (await api.get(f"/api/skills/{uuid.uuid4()}/versions")).status_code == 404
    assert (await api.get("/api/skills/not-a-uuid/versions")).status_code == 404
    assert (await api.get(f"/api/skills/{skill['id']}/versions/99")).status_code == 404


# -- restore ------------------------------------------------------------------


async def test_restore_creates_a_new_version_and_leaves_the_old_one_alone(
    api: httpx.AsyncClient, system_client: FakeSystemClient
) -> None:
    """History is immutable, and the restored content is scanned like
    any other write rather than trusted because it was here before."""
    skill = await _create(api, _skill(body="Original."))
    await api.patch(
        f"/api/skills/{skill['id']}", json={"content_md": _skill(body="Replacement.")}, headers=CSRF
    )
    before = len(system_client.started)

    restored = await api.post(f"/api/skills/{skill['id']}/versions/1/restore", headers=CSRF)
    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert body["version"] == 3
    assert "Original." in body["content_md"]

    versions = (await api.get(f"/api/skills/{skill['id']}/versions")).json()["items"]
    assert [v["version"] for v in versions] == [3, 2, 1]
    assert [v["is_active"] for v in versions] == [True, False, False]

    original = (await api.get(f"/api/skills/{skill['id']}/versions/1")).json()
    assert "Original." in original["content_md"]  # untouched
    assert original["is_active"] is False

    assert len(system_client.started) == before + 1  # the funnel dispatched a scan


async def test_restoring_a_quarantined_version_re_quarantines_rather_than_refusing(
    api: httpx.AsyncClient,
) -> None:
    """The funnel is the guarantee. A pre-check here would be a second place for
    the quarantine rule to live, and it would drift."""
    skill = await _create(api, QUARANTINED_SKILL)
    fixed = "---\nname: leaky-skill\ndescription: The credential is gone now.\n---\n\nClean.\n"
    await api.patch(f"/api/skills/{skill['id']}", json={"content_md": fixed}, headers=CSRF)

    restored = await api.post(f"/api/skills/{skill['id']}/versions/1/restore", headers=CSRF)
    assert restored.status_code == 200, restored.text
    assert restored.json()["version"] == 3
    assert restored.json()["scan_status"] == "quarantined"


async def test_restoring_an_unknown_version_is_a_404(api: httpx.AsyncClient) -> None:
    skill = await _create(api, _skill())
    resp = await api.post(f"/api/skills/{skill['id']}/versions/7/restore", headers=CSRF)
    assert resp.status_code == 404, resp.text


# -- delete guard -------------------------------------------------------------


async def test_delete_refuses_while_an_agent_is_using_the_skill(api: httpx.AsyncClient) -> None:
    """Before this guard the cascade removed the agent's pin and the harness
    raised at run time on a version it could no longer find."""
    skill = await _create(api, _skill())
    await _attach_agent(api, [skill["skill_version_id"]])

    resp = await api.delete(f"/api/skills/{skill['id']}", headers=CSRF)
    assert resp.status_code == 409, resp.text
    error = resp.json()["error"]
    assert error["code"] == "skill_attached"
    assert "1 agent" in error["message"]
    assert "detach it first" in error["message"]

    assert (await _listed(api, skill["id"]))["attached_agents"] == 1  # nothing was removed


async def test_delete_names_how_many_agents(api: httpx.AsyncClient) -> None:
    skill = await _create(api, _skill())
    await _attach_agent(api, [skill["skill_version_id"]])
    await _attach_agent(api, [skill["skill_version_id"]])
    resp = await api.delete(f"/api/skills/{skill['id']}", headers=CSRF)
    assert resp.status_code == 409
    assert "2 agents" in resp.json()["error"]["message"]


async def test_delete_succeeds_when_nothing_uses_the_skill(api: httpx.AsyncClient) -> None:
    skill = await _create(api, _skill())
    assert (await api.delete(f"/api/skills/{skill['id']}", headers=CSRF)).status_code == 204
    assert (await api.get("/api/skills")).json()["items"] == []


async def test_delete_of_an_unknown_skill_is_still_a_404(api: httpx.AsyncClient) -> None:
    assert (await api.delete(f"/api/skills/{uuid.uuid4()}", headers=CSRF)).status_code == 404


# -- RLS ----------------------------------------------------------------------


async def test_the_new_endpoints_are_fenced_by_workspace(ws_app: FastAPI) -> None:
    alice, _ = await _register(ws_app)
    bob, _ = await _register(ws_app)
    try:
        skill = await _create(alice, _skill())
        skill_id = skill["id"]
        for method, path in (
            ("GET", f"/api/skills/{skill_id}/versions"),
            ("GET", f"/api/skills/{skill_id}/versions/1"),
            ("POST", f"/api/skills/{skill_id}/versions/1/restore"),
            ("DELETE", f"/api/skills/{skill_id}"),
        ):
            resp = await bob.request(method, path, headers=CSRF)
            assert resp.status_code == 404, f"{method} {path}: {resp.text}"
        # Alice's skill is untouched by any of it.
        assert (await alice.get(f"/api/skills/{skill_id}/versions")).json()["items"][0][
            "version"
        ] == 1
    finally:
        await alice.aclose()
        await bob.aclose()
