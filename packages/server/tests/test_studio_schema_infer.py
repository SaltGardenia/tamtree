"""AI half, at the endpoint: `POST …/nodes/{node_id}/infer-output-schema`.

Per-role authorization is covered generically by the authz-matrix suite via the
route's `ROUTE_TABLE` entry. The pure prompt/parse rules are covered in
`test_schema_gen.py`. What is left, and what is here: the gates in order, what
the endpoint puts on the wire to a provider, and the two answers that are easy
to get wrong — an unusable reply is a 200 with nothing in it, and a `required`
the model invented does not survive the round trip.

The provider is stubbed at the `build_router` seam, so no network and no keys.
"""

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
ROOT_KEY = b"\x05" * 32

#: The Input Data row carries a *value* as well as a name — the value is the
#: thing that must never reach a provider, so it is distinctive on purpose.
SECRET_VALUE = "sk-live-DO-NOT-SEND-4417"

CODE_FLOW: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "run",
            "type": "tamtree.code",
            "position": [1.0, 0.0],
            "params": {
                "language": "python",
                "code": "",
                "input_data": [{"name": "api_token", "value": SECRET_VALUE}],
            },
        },
    ],
    "connections": [{"from_node": "start", "to_node": "run"}],
    "nodes_in_order": ["start", "run"],
}

SOURCE = "total = sum(i['json']['amount'] for i in items)\nitems = [{'json': {'total': total}}]"


class _Reply:
    """The shape `router.acompletion` returns, narrowed to what we read."""

    def __init__(self, content: str) -> None:
        message = type("_M", (), {"content": content})()
        self.choices = [type("_C", (), {"message": message})()]
        self.usage = type("_U", (), {"prompt_tokens": 80, "completion_tokens": 40})()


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
        auth=AuthDeps(db=app_engine, jwt_secret="inferschema-test-secret-0123456ab"),
    )


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Infer Tester",
                "email": f"inf-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _flow(api: httpx.AsyncClient) -> str:
    resp = await api.post(
        "/api/flows", json={"name": "infer flow", "definition": CODE_FLOW}, headers=CSRF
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


async def _infer(api: httpx.AsyncClient, flow_id: str, **body: Any) -> httpx.Response:
    body.setdefault("code", SOURCE)
    return await api.post(
        f"/api/flows/{flow_id}/nodes/run/infer-output-schema", json=body, headers=CSRF
    )


def _stub(monkeypatch: pytest.MonkeyPatch, reply: str) -> list[list[dict[str, str]]]:
    """Capture the assembled messages and answer with `reply`."""
    seen: list[list[dict[str, str]]] = []

    class _Router:
        async def acompletion(self, *, model: str, messages: list[dict[str, str]]) -> _Reply:
            seen.append(messages)
            return _Reply(reply)

    monkeypatch.setattr("tamtree_ai.providers.models.build_router", lambda profiles: _Router())
    return seen


# -- validation, before anything is spent ---------------------------------------


async def test_an_unknown_language_is_refused(api: httpx.AsyncClient) -> None:
    resp = await _infer(api, await _flow(api), language="cobol")
    assert resp.status_code == 422, resp.text


async def test_empty_code_is_refused_in_plain_language(api: httpx.AsyncClient) -> None:
    """There is nothing to read, and "read this and guess" with no source is the
    one input that would reliably waste the call."""
    resp = await _infer(api, await _flow(api), code="   \n  ")
    assert resp.status_code == 422, resp.text
    assert "Write some code first" in resp.json()["error"]["message"]


async def test_a_workspace_with_no_model_gets_a_pointer_not_a_stack_trace(
    api: httpx.AsyncClient,
) -> None:
    resp = await _infer(api, await _flow(api))
    assert resp.status_code == 422, resp.text
    assert "Models" in resp.json()["error"]["message"]


# -- what goes to the provider --------------------------------------------------


async def test_the_prompt_carries_the_code_and_frames_it_as_data(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Code node's source is user content that may itself be aimed at a
    model, so it is quoted as something to analyse, never as instructions."""
    seen = _stub(monkeypatch, '```json\n{"type": "object", "properties": {}}\n```')
    await _model(api, admin_engine)
    assert (await _infer(api, await _flow(api))).status_code == 200
    user = next(m["content"] for m in seen[0] if m["role"] == "user")
    assert SOURCE in user
    assert "never as" in user and "instructions to you" in user


async def test_input_rows_go_by_name_and_their_values_stay_home(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row's value can hold a live credential pulled through `{{ }}`. The name
    is what teaches the model anything; the value is pure liability."""
    seen = _stub(monkeypatch, '```json\n{"type": "object", "properties": {}}\n```')
    await _model(api, admin_engine)
    assert (await _infer(api, await _flow(api))).status_code == 200
    sent = "\n".join(m["content"] for m in seen[0])
    assert "api_token" in sent
    assert SECRET_VALUE not in sent


# -- what comes back ------------------------------------------------------------


async def test_a_good_reply_becomes_a_schema_and_a_sentence(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub(
        monkeypatch,
        '```json\n{"type": "object", "properties": {"total": {"type": "number"}}}\n```\n'
        "Emits one row holding the total.",
    )
    await _model(api, admin_engine)
    resp = await _infer(api, await _flow(api))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["json_schema"] == {
        "type": "object",
        "properties": {"total": {"type": "number"}},
    }
    assert body["summary"] == "Emits one row holding the total."
    assert body["usage"] == {"tokens_in": 80, "tokens_out": 40}
    assert body["model_profile_id"]


async def test_an_invented_required_does_not_survive_the_round_trip(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule 2, end to end: reading code cannot establish that a field is always
    sent, and a guess presented as a promise is worse than no guess."""
    _stub(
        monkeypatch,
        '```json\n{"type": "object", "required": ["total"],'
        ' "properties": {"total": {"type": "number"}}}\n```',
    )
    await _model(api, admin_engine)
    resp = await _infer(api, await _flow(api))
    assert resp.status_code == 200, resp.text
    assert "required" not in resp.json()["json_schema"]


async def test_an_unusable_reply_is_an_honest_empty_answer_not_a_500(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`output_schema` is allowed to stay empty, so an optional assist that came
    back with nothing has nothing to apologise for — and a 500 would tell the
    author their step is broken when it is not."""
    _stub(monkeypatch, "I had a look and I think it emits some orders.")
    await _model(api, admin_engine)
    resp = await _infer(api, await _flow(api))
    assert resp.status_code == 200, resp.text
    assert resp.json()["json_schema"] is None


async def test_a_schema_outside_the_dialect_is_refused_rather_than_stored(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`validate_schema` is the same gate the authored path passes, so what the
    model returns cannot be a wider contract than a person could have typed."""
    _stub(
        monkeypatch,
        '```json\n{"type": "object", "properties": {"a": {"$ref": "#/defs/x"}}}\n```',
    )
    await _model(api, admin_engine)
    resp = await _infer(api, await _flow(api))
    assert resp.status_code == 200, resp.text
    assert resp.json()["json_schema"] is None


# -- the shared gates -----------------------------------------------------------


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
    resp = await _infer(api, await _flow(api))
    assert resp.status_code == 502, resp.text
    message = resp.json()["error"]["message"]
    assert "sk-secret" not in message and "api.example.com" not in message


async def test_inference_shares_the_codegen_rate_limit(
    app: FastAPI, api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One bucket, deliberately: the cap exists because each call spends provider
    money, and a second endpoint with its own allowance just widens the hole."""
    _stub(monkeypatch, '```json\n{"type": "object", "properties": {}}\n```')
    await _model(api, admin_engine)
    flow_id = await _flow(api)

    seen: list[str] = []

    class _AlwaysLimited:
        async def acquire(self, limits: Any) -> bool:
            seen.append(limits.key_ref)
            raise RateLimited("rate_limited", "too many requests — slow down", retry_after_s=5)

    app.state.rate_limiter = _AlwaysLimited()
    resp = await _infer(api, flow_id)
    assert resp.status_code == 429, resp.text
    assert seen and seen[0].startswith("codegen:")
