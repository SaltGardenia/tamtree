"""Codegen endpoint gates: `POST …/nodes/{node_id}/generate-code`.

Per-role authorization is covered generically by the authz-matrix suite via the
route's `ROUTE_TABLE` entry. Here: validation, the no-model refusal, the
rate limit, the sanitized provider error, and — the one that matters —
that a successful generation returns *text* and never executes anything (ST-7).

The provider is stubbed at the `build_router` seam, so no network and no keys.
"""

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.platform.ratelimit import RateLimited
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x03" * 32

CODE_FLOW: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "run",
            "type": "tamtree.code",
            "position": [1.0, 0.0],
            "params": {"language": "python", "code": ""},
        },
    ],
    "connections": [{"from_node": "start", "to_node": "run"}],
    "nodes_in_order": ["start", "run"],
}


class _Reply:
    """The shape `router.acompletion` returns, narrowed to what we read."""

    def __init__(self, content: str) -> None:
        message = type("_M", (), {"content": content})()
        self.choices = [type("_C", (), {"message": message})()]
        self.usage = type("_U", (), {"prompt_tokens": 120, "completion_tokens": 30})()


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
def app(
    engine_role_engine: AsyncEngine, app_engine: AsyncEngine, registry: PluginRegistry
) -> FastAPI:
    return create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=EnvelopeCrypto(ROOT_KEY),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="codegen-test-secret-0123456789ab"),
    )


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Codegen Tester",
                "email": f"gen-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _flow(api: httpx.AsyncClient) -> str:
    resp = await api.post(
        "/api/flows", json={"name": "gen flow", "definition": CODE_FLOW}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def _model(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> None:
    """Seed the workspace's default profile directly: the models API writes as
    the app role, while these routes hold an engine-role connection."""
    resp = await api.post(
        "/api/end-users",
        json={"channel": "widget", "external_id": f"v-{uuid.uuid4().hex[:8]}"},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    async with admin_engine.begin() as conn:
        workspace_id = str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM end_users WHERE id = :id"),
                    {"id": resp.json()["id"]},
                )
            ).scalar_one()
        )
        await conn.execute(
            text(
                "INSERT INTO model_profiles (workspace_id, name, provider, model, is_default)"
                " VALUES (:ws, 'default', 'fake', 'fakemodel', true)"
            ),
            {"ws": workspace_id},
        )


async def _generate(api: httpx.AsyncClient, flow_id: str, **body: Any) -> httpx.Response:
    body.setdefault("prompt", "double every amount")
    return await api.post(f"/api/flows/{flow_id}/nodes/run/generate-code", json=body, headers=CSRF)


def _stub(monkeypatch: pytest.MonkeyPatch, reply: str) -> list[list[dict[str, str]]]:
    """Capture the assembled messages and answer with `reply`."""
    seen: list[list[dict[str, str]]] = []

    class _Router:
        async def acompletion(self, *, model: str, messages: list[dict[str, str]]) -> _Reply:
            seen.append(messages)
            return _Reply(reply)

    monkeypatch.setattr("tamtree_ai.providers.models.build_router", lambda profiles: _Router())
    return seen


# -- validation -----------------------------------------------------------------


async def test_an_unknown_language_is_refused(api: httpx.AsyncClient) -> None:
    resp = await _generate(api, await _flow(api), language="cobol")
    assert resp.status_code == 422, resp.text


async def test_an_unknown_mode_is_refused(api: httpx.AsyncClient) -> None:
    resp = await _generate(api, await _flow(api), mode="rewrite-everything")
    assert resp.status_code == 422, resp.text


async def test_an_empty_prompt_is_refused_in_plain_language(api: httpx.AsyncClient) -> None:
    resp = await _generate(api, await _flow(api), prompt="   ")
    assert resp.status_code == 422, resp.text
    assert "Describe what you want" in resp.json()["error"]["message"]


async def test_a_workspace_with_no_model_gets_a_pointer_not_a_stack_trace(
    api: httpx.AsyncClient,
) -> None:
    resp = await _generate(api, await _flow(api))
    assert resp.status_code == 422, resp.text
    assert "Models" in resp.json()["error"]["message"]


# -- the call -------------------------------------------------------------------


async def test_generation_returns_code_and_summary_without_running_anything(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ST-7's first half: the endpoint's whole output is text. There is no
    # execution path here at all — applying the code is a param edit the user
    # makes, and running it goes through the same sandbox as a paste.
    _stub(monkeypatch, "```python\nitems = [{'json': {'n': 1}}]\n```\nEmits one item.")
    await _model(api, admin_engine)
    resp = await _generate(api, await _flow(api))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["code"] == "items = [{'json': {'n': 1}}]"
    assert body["summary"] == "Emits one item."
    assert body["usage"] == {"tokens_in": 120, "tokens_out": 30}
    assert body["model_profile_id"]


async def test_the_prompt_carries_the_step_contract(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _stub(monkeypatch, "```\nitems = items\n```")
    await _model(api, admin_engine)
    assert (await _generate(api, await _flow(api))).status_code == 200
    user = next(m["content"] for m in seen[0] if m["role"] == "user")
    assert "already bound" in user
    assert "double every amount" in user


async def test_a_provider_failure_is_sanitized_to_a_502(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A provider error string can embed the endpoint URL and request
    # fragments. None of it may reach the editor.
    class _Boom:
        async def acompletion(self, **kwargs: Any) -> Any:
            raise RuntimeError("401 from https://api.example.com/v1/chat key=sk-secret")

    monkeypatch.setattr("tamtree_ai.providers.models.build_router", lambda profiles: _Boom())
    await _model(api, admin_engine)
    resp = await _generate(api, await _flow(api))
    assert resp.status_code == 502, resp.text
    message = resp.json()["error"]["message"]
    assert "sk-secret" not in message and "api.example.com" not in message


async def test_generation_is_rate_limited(
    app: FastAPI, api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub(monkeypatch, "```\nitems = items\n```")
    await _model(api, admin_engine)
    flow_id = await _flow(api)

    class _AlwaysLimited:
        async def acquire(self, limits: Any) -> bool:
            raise RateLimited("rate_limited", "too many requests — slow down", retry_after_s=5)

    app.state.rate_limiter = _AlwaysLimited()
    resp = await _generate(api, flow_id)
    assert resp.status_code == 429, resp.text


# -- ST-7: generated code is not privileged -------------------------------------


@pytest.mark.code_security
async def test_st_7_generated_code_hits_the_same_walls_as_hand_written_code(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The containment argument, asserted rather than assumed.

    A model can be talked into emitting hostile code — through the user's own
    prompt, or through prompt injection riding in upstream sample data. What
    makes that tolerable is that generation produces text and nothing else: the
    user applies it by hand, and it then executes through the identical sandbox.
    So take the model's output and actually run it, and require the same refusal
    a pasted payload gets.
    """
    hostile = "import socket\nsocket.create_connection(('127.0.0.1', 8099), timeout=1)"
    _stub(monkeypatch, f"```python\n{hostile}\n```\nOpens a connection.")
    await _model(api, admin_engine)
    flow_id = await _flow(api)

    generated = await _generate(api, flow_id, prompt="connect to a local port")
    assert generated.status_code == 200, generated.text
    code = generated.json()["code"]
    assert code == hostile  # nothing sanitized the code away — it is run as-is

    # The user applies it and runs it: the ordinary Run Code path, no bypass.
    ran = await api.post(
        f"/api/flows/{flow_id}/nodes/run/test-code",
        json={"language": "python", "code": code},
        headers=CSRF,
    )
    assert ran.status_code == 200, ran.text
    body = ran.json()
    assert body["ok"] is False
    assert "network access is disabled" in body["error"]


@pytest.mark.code_security
async def test_st_7_generation_itself_executes_nothing(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The other half: the generate endpoint must not run what it produced. A
    # payload that writes a marker file would leave one behind if it did.
    marker = "/tmp/tamtree-st7-marker"
    _stub(monkeypatch, f"```python\nopen({marker!r}, 'w').write('x')\n```\nWrites a file.")
    await _model(api, admin_engine)
    resp = await _generate(api, await _flow(api), prompt="write a file")
    assert resp.status_code == 200, resp.text
    assert not os.path.exists(marker)
