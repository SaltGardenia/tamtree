"""`GET/POST
/api/guardrails/summary` — the cached AI summary. GET never costs a model
call (only POST does); POST reuses the workspace's judge profile (decision
0d) and records an audit entry; a second POST inside the cooldown window
429s rather than spending another model call for nothing.

The provider is stubbed at the `build_router` seam, same pattern as
`test_policy_preview_api.py`.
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
ROOT_KEY = b"\x05" * 32


class _Reply:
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
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=EnvelopeCrypto(ROOT_KEY),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="summary-test-secret-0123456789ab"),
    )


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Summary Tester",
                "email": f"sum-{uuid.uuid4().hex[:10]}@example.com",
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
    seen: list[list[dict[str, str]]] = []

    class _Router:
        async def acompletion(self, *, model: str, messages: list[dict[str, str]]) -> _Reply:
            seen.append(messages)
            return _Reply(reply)

    monkeypatch.setattr("tamtree_ai.providers.models.build_router", lambda profiles: _Router())
    return seen


async def test_summary_empty_before_any_generation(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    await _workspace_id(api, admin_engine)
    resp = await api.get("/api/guardrails/summary")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["summary"] is None
    assert body["fingerprint"] is None


async def test_summary_409s_with_no_judge_configured(api: httpx.AsyncClient) -> None:
    resp = await api.post("/api/guardrails/summary", headers=CSRF)
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "judge_not_configured"


async def test_summary_generate_writes_a_cached_summary_and_audits_it(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await _workspace_id(api, admin_engine)
    await _set_judge(api, admin_engine, ws)
    _stub(monkeypatch, "  Two things need your attention.  ")

    resp = await api.post("/api/guardrails/summary", headers=CSRF)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["summary"] == "Two things need your attention."  # POST strips whitespace
    assert body["model_profile"] == "guard-judge"
    assert body["fingerprint"] is not None
    assert body["days"] == 14

    fetched = await api.get("/api/guardrails/summary")
    assert fetched.status_code == 200
    assert fetched.json() == body

    async with admin_engine.begin() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT action, target_type FROM audit_log"
                    " WHERE workspace_id = :ws AND action = 'guardrail_summary.generate'"
                ),
                {"ws": ws},
            )
        ).all()
    assert len(rows) == 1
    assert rows[0].target_type == "guardrail_summary"


async def test_summary_two_gets_make_zero_model_calls(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await _workspace_id(api, admin_engine)
    await _set_judge(api, admin_engine, ws)
    seen = _stub(monkeypatch, "All clear.")

    generated = await api.post("/api/guardrails/summary", headers=CSRF)
    assert generated.status_code == 200, generated.text
    assert len(seen) == 1  # the POST itself is the only completion so far

    await api.get("/api/guardrails/summary")
    await api.get("/api/guardrails/summary")
    assert len(seen) == 1  # neither GET called the model


async def test_summary_regenerate_is_rate_limited(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await _workspace_id(api, admin_engine)
    await _set_judge(api, admin_engine, ws)
    _stub(monkeypatch, "All clear.")

    first = await api.post("/api/guardrails/summary", headers=CSRF)
    assert first.status_code == 200, first.text

    second = await api.post("/api/guardrails/summary", headers=CSRF)
    assert second.status_code == 429, second.text
    error = second.json()["error"]
    assert error["code"] == "rate_limited"
    assert error["detail"]["retry_after_s"] > 0


async def test_summary_provider_failure_sanitized_to_502(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await _workspace_id(api, admin_engine)
    await _set_judge(api, admin_engine, ws)

    class _Boom:
        async def acompletion(self, **kwargs: Any) -> Any:
            raise RuntimeError("401 from https://api.example.com/v1/chat key=sk-secret")

    monkeypatch.setattr("tamtree_ai.providers.models.build_router", lambda profiles: _Boom())
    resp = await api.post("/api/guardrails/summary", headers=CSRF)
    assert resp.status_code == 502, resp.text
    message = resp.json()["error"]["message"]
    assert "sk-secret" not in message and "api.example.com" not in message

    # A failed generation must not have written a row a later GET would serve.
    fetched = await api.get("/api/guardrails/summary")
    assert fetched.json()["summary"] is None


async def test_summary_fingerprint_changes_when_a_policy_is_added(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """/the whole premise: the fingerprint must move when the rule config
    it was written from does, so a stale summary can be marked before it says
    something no longer true. The cooldown is bypassed here — this test is
    about fingerprint sensitivity, not the rate limit (covered above)."""
    ws = await _workspace_id(api, admin_engine)
    await _set_judge(api, admin_engine, ws)
    monkeypatch.setattr("tamtree_server.guardrails.api._SUMMARY_COOLDOWN_S", 0)
    _stub(monkeypatch, "All clear.")

    first = await api.post("/api/guardrails/summary", headers=CSRF)
    assert first.status_code == 200, first.text
    first_fingerprint = first.json()["fingerprint"]

    created = await api.post(
        "/api/policies", json={"name": "New rule", "content_md": "Be nice."}, headers=CSRF
    )
    assert created.status_code == 201, created.text

    second = await api.post("/api/guardrails/summary", headers=CSRF)
    assert second.status_code == 200, second.text
    second_fingerprint = second.json()["fingerprint"]
    assert second_fingerprint != first_fingerprint
    assert len(second_fingerprint["policies"]) == len(first_fingerprint["policies"]) + 1
    assert any(row["name"] == "New rule" for row in second_fingerprint["policies"])


async def test_summary_fingerprint_guardrails_matches_list_guardrails(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fingerprint's `guardrails` must describe the same population
    `GET /api/guardrails` does — every registered detector, defaults filled
    in for the ones with no override row — not just the detectors that
    happen to have a customization row. Getting this wrong makes mark a
    just-written summary 'material'-stale immediately, since a fresh
    workspace with zero overrides would fingerprint zero guardrail rows
    against `list_guardrails`'s full registry."""
    ws = await _workspace_id(api, admin_engine)
    await _set_judge(api, admin_engine, ws)
    _stub(monkeypatch, "All clear.")

    generated = await api.post("/api/guardrails/summary", headers=CSRF)
    assert generated.status_code == 200, generated.text
    fingerprint = generated.json()["fingerprint"]

    listed = await api.get("/api/guardrails")
    assert listed.status_code == 200, listed.text
    listed_items = listed.json()["items"]

    assert len(fingerprint["guardrails"]) == len(listed_items)
    assert {row["detector"] for row in fingerprint["guardrails"]} == {
        row["detector"] for row in listed_items
    }


async def test_summary_fingerprint_policy_timestamp_matches_list_policies(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fingerprint's `policies[].updated_at` must be the exact string
    `GET /api/policies` sends the frontend, not just an equivalent instant —
    the freshness check is a plain string compare (`guardrails.ts`'s
    `policySnapshotsEqual`), not a datetime parse. Pydantic serializes a UTC
    `datetime` with a trailing `Z`; a bare `.isoformat()` on the same value
    produces `+00:00` instead — a mismatch on every policy, on every
    generate, that would mark a just-written summary 'material'-stale
    immediately even with zero real changes."""
    ws = await _workspace_id(api, admin_engine)
    await _set_judge(api, admin_engine, ws)
    _stub(monkeypatch, "All clear.")

    created = await api.post(
        "/api/policies", json={"name": "New rule", "content_md": "Be nice."}, headers=CSRF
    )
    assert created.status_code == 201, created.text

    generated = await api.post("/api/guardrails/summary", headers=CSRF)
    assert generated.status_code == 200, generated.text
    fingerprint_policies = generated.json()["fingerprint"]["policies"]

    listed = await api.get("/api/policies")
    assert listed.status_code == 200, listed.text
    listed_by_id = {row["id"]: row for row in listed.json()["items"]}

    assert fingerprint_policies, "expected at least the policy just created"
    for row in fingerprint_policies:
        assert row["updated_at"] == listed_by_id[row["id"]]["updated_at"]


async def test_summary_data_mentions_a_written_rule_by_name(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The DATA block the model sees must carry the workspace's own policy
    names, not just aggregate counts — otherwise the model has nothing to
    write question 3 ("what is it set up to do?") from."""
    ws = await _workspace_id(api, admin_engine)
    await _set_judge(api, admin_engine, ws)
    created = await api.post(
        "/api/policies",
        json={
            "name": "Refund promises",
            "content_md": "Never over $50.",
            "enforcement": "mandatory",
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    seen = _stub(monkeypatch, "All clear.")

    resp = await api.post("/api/guardrails/summary", headers=CSRF)
    assert resp.status_code == 200, resp.text
    user_message = next(m["content"] for m in seen[0] if m["role"] == "user")
    assert "Refund promises" in user_message
    assert "mandatory" in user_message
