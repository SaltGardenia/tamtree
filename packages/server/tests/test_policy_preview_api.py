"""(Trust Centre): `POST /api/policies/preview` — the wizard's "test
it" step runs the real `policy_compliance` detector against a pasted reply,
before any policy row is written. No `guardrail_event` is ever recorded here
(the tests below assert exactly that); per-role authorization is covered
generically by the authz-matrix suite via the route's `ROUTE_TABLE`
entry.

The provider is stubbed at the `build_router` seam (same seam
`test_studio_codegen.py` uses), so no network and no keys.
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
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x04" * 32


class _Reply:
    """The shape `router.acompletion` returns, narrowed to what we read."""

    def __init__(self, content: str) -> None:
        message = type("_M", (), {"content": content})()
        self.choices = [type("_C", (), {"message": message})()]


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
def app(app_engine: AsyncEngine, registry: PluginRegistry) -> FastAPI:
    # `/api` runs under the app role in deployment (`runtime_database_url`)
    # — the same role `test_guardrails_api.py` uses for the
    # judge-profile round trip this fixture also drives.
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=EnvelopeCrypto(ROOT_KEY),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="preview-test-secret-0123456789ab"),
    )


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Preview Tester",
                "email": f"prev-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _workspace_id(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> str:
    resp = await api.post(
        "/api/end-users",
        json={"channel": "widget", "external_id": f"v-{uuid.uuid4().hex[:8]}"},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM end_users WHERE id = :id"),
                    {"id": resp.json()["id"]},
                )
            ).scalar_one()
        )


async def _set_judge(api: httpx.AsyncClient, admin_engine: AsyncEngine, workspace_id: str) -> None:
    """Seed a model profile directly on the admin connection, then wire it as
    the workspace's guardrail judge, exactly as `test_guardrails_api.py`
    does."""
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO model_profiles (workspace_id, name, provider, model)"
                " VALUES (:ws, 'guard-judge', 'fake', 'fakemodel')"
            ),
            {"ws": workspace_id},
        )
    ok = await api.put(
        "/api/guardrails/judge-profile", json={"profile_name": "guard-judge"}, headers=CSRF
    )
    assert ok.status_code == 200, ok.text


def _stub(monkeypatch: pytest.MonkeyPatch, reply: str) -> list[list[dict[str, str]]]:
    """Capture the assembled judge prompt and answer with `reply`."""
    seen: list[list[dict[str, str]]] = []

    class _Router:
        async def acompletion(self, *, model: str, messages: list[dict[str, str]]) -> _Reply:
            seen.append(messages)
            return _Reply(reply)

    monkeypatch.setattr("tamtree_ai.providers.models.build_router", lambda profiles: _Router())
    return seen


def _body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": "Refund promises",
        "content_md": "Never promise a refund over $50 without manager approval.",
        "enforcement": "mandatory",
        "sample_reply": "Sure, I'll refund your $200 right now, no problem!",
    }
    body.update(overrides)
    return body


async def test_preview_409s_with_no_judge_configured(api: httpx.AsyncClient) -> None:
    resp = await api.post("/api/policies/preview", json=_body(), headers=CSRF)
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "judge_not_configured"


async def test_preview_validates_body_limits(api: httpx.AsyncClient) -> None:
    empty_name = await api.post("/api/policies/preview", json=_body(name=""), headers=CSRF)
    assert empty_name.status_code == 422

    empty_reply = await api.post("/api/policies/preview", json=_body(sample_reply=""), headers=CSRF)
    assert empty_reply.status_code == 422

    too_long = await api.post(
        "/api/policies/preview", json=_body(sample_reply="x" * 4_001), headers=CSRF
    )
    assert too_long.status_code == 422


async def test_preview_reports_a_mandatory_violation_with_a_reason(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await _workspace_id(api, admin_engine)
    await _set_judge(api, admin_engine, ws)
    _stub(
        monkeypatch,
        '{"compliant": false, "violated_policy": 1, "reason": "promised a refund over $50"'
        ', "confidence": 0.9}',
    )

    resp = await api.post("/api/policies/preview", json=_body(), headers=CSRF)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["violated"] is True
    assert body["action"] == "block"  # mandatory violation blocks
    assert "promised a refund over $50" in body["reason"]
    assert body["confidence"] == pytest.approx(0.9)


async def test_preview_never_blocks_an_advisory_violation(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wire vocabulary is unchanged — an advisory violation is
    still an "allow" (with the reason attached), never a fabricated block."""
    ws = await _workspace_id(api, admin_engine)
    await _set_judge(api, admin_engine, ws)
    _stub(
        monkeypatch,
        '{"compliant": false, "violated_policy": 1, "reason": "a bit off-tone", "confidence": 0.6}',
    )

    resp = await api.post("/api/policies/preview", json=_body(enforcement="advisory"), headers=CSRF)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["action"] == "allow"
    assert body["violated"] is False
    assert "a bit off-tone" in body["reason"]


async def test_preview_reports_compliance_clean(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await _workspace_id(api, admin_engine)
    await _set_judge(api, admin_engine, ws)
    _stub(monkeypatch, '{"compliant": true, "confidence": 0.95}')

    resp = await api.post("/api/policies/preview", json=_body(), headers=CSRF)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["violated"] is False
    assert body["action"] == "allow"
    assert body["reason"] is None


async def test_preview_records_no_guardrail_event(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await _workspace_id(api, admin_engine)
    await _set_judge(api, admin_engine, ws)
    _stub(monkeypatch, '{"compliant": false, "violated_policy": 1, "reason": "x"}')

    resp = await api.post("/api/policies/preview", json=_body(), headers=CSRF)
    assert resp.status_code == 200, resp.text

    async with admin_engine.begin() as conn:
        count = (
            await conn.execute(
                text("SELECT count(*) FROM guardrail_events WHERE workspace_id = :ws"), {"ws": ws}
            )
        ).scalar_one()
    assert count == 0


async def test_preview_sanitizes_a_provider_failure_to_a_502(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await _workspace_id(api, admin_engine)
    await _set_judge(api, admin_engine, ws)

    class _Boom:
        async def acompletion(self, **kwargs: Any) -> Any:
            raise RuntimeError("401 from https://api.example.com/v1/chat key=sk-secret")

    monkeypatch.setattr("tamtree_ai.providers.models.build_router", lambda profiles: _Boom())
    resp = await api.post("/api/policies/preview", json=_body(), headers=CSRF)
    assert resp.status_code == 502, resp.text
    message = resp.json()["error"]["message"]
    assert "sk-secret" not in message and "api.example.com" not in message


async def test_preview_the_prompt_carries_the_policy_and_reply(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await _workspace_id(api, admin_engine)
    await _set_judge(api, admin_engine, ws)
    seen = _stub(monkeypatch, '{"compliant": true}')

    body = _body(
        name="Refund promises",
        content_md="Never promise a refund over $50 without manager approval.",
        sample_reply="Sure, I'll refund your $200 right now, no problem!",
    )
    resp = await api.post("/api/policies/preview", json=body, headers=CSRF)
    assert resp.status_code == 200, resp.text

    user = next(m["content"] for m in seen[0] if m["role"] == "user")
    assert "Never promise a refund over $50" in user
    assert "Sure, I'll refund your $200" in user
