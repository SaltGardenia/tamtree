"""`/api/targets`: add, verify, change and remove a verified target.

Which roles reach each route is pinned in `test_authz_snapshot.py`.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.targets.verify import VerifyResult
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.targets import api as targets_api
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


@pytest.fixture
def targets_app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="targets-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(targets_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    transport = httpx.ASGITransport(app=targets_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Target Tester",
                "email": f"targets-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client, register.json()["workspace_id"]


class _Verifier:
    def __init__(self, method: str) -> None:
        self.method = method
        self.ok = True

    async def verify(self, kind: str, value: str, token: str) -> VerifyResult:
        return VerifyResult(True) if self.ok else VerifyResult(False, "token not found")


@pytest.fixture
def verifiers(monkeypatch: pytest.MonkeyPatch) -> dict[str, _Verifier]:
    fakes = {"dns": _Verifier("dns"), "http": _Verifier("http")}
    monkeypatch.setattr(targets_api, "default_verifiers", lambda **_: fakes)
    return fakes


async def _create(client: httpx.AsyncClient, **body: Any) -> httpx.Response:
    return await client.post("/api/targets", json=body, headers=CSRF)


async def _audit(admin_engine: AsyncEngine, workspace_id: str) -> list[str]:
    async with admin_engine.begin() as conn:
        rows = await conn.execute(
            text(
                "SELECT action FROM audit_log WHERE workspace_id = CAST(:ws AS uuid)"
                " AND target_type = 'target' ORDER BY created_at"
            ),
            {"ws": workspace_id},
        )
        return [row[0] for row in rows]


async def test_create_normalizes_and_gives_instructions(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = api
    dns = await _create(client, kind="domain", value="Example.COM.", method="dns")
    assert dns.status_code == 201, dns.text
    body = dns.json()
    assert body["value"] == "example.com"
    assert body["state"] == "pending"
    assert body["instructions"]["location"] == "example.com"
    assert body["instructions"]["content"].startswith("tamtree-verify=")

    http = await _create(client, kind="url", value="https://Example.com:443/app?x=1", method="http")
    assert http.status_code == 201, http.text
    assert http.json()["value"] == "https://example.com/app"
    assert (
        http.json()["instructions"]["location"]
        == "https://example.com/.well-known/tamtree-verify.txt"
    )

    listed = (await client.get("/api/targets")).json()["items"]
    assert [item["value"] for item in listed] == ["example.com", "https://example.com/app"]


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "domain", "value": "https://example.com", "method": "dns"},
        {"kind": "domain", "value": "10.0.0.1", "method": "dns"},
        {"kind": "url", "value": "example.com", "method": "http"},
        {"kind": "domain", "value": "example.com", "method": "http", "include_subdomains": True},
        {"kind": "domain", "value": "example.com", "method": "ftp"},
    ],
)
async def test_create_refuses(api: tuple[httpx.AsyncClient, str], body: dict[str, Any]) -> None:
    client, _ = api
    assert (await _create(client, **body)).status_code == 422


async def test_duplicate_is_a_conflict(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    assert (
        await _create(client, kind="domain", value="dup.example", method="dns")
    ).status_code == 201
    again = await _create(client, kind="domain", value="DUP.example", method="http")
    assert again.status_code == 409


async def test_verify_then_recheck_lapses(
    api: tuple[httpx.AsyncClient, str],
    verifiers: dict[str, _Verifier],
    admin_engine: AsyncEngine,
) -> None:
    client, workspace_id = api
    target = (await _create(client, kind="domain", value="v.example", method="dns")).json()
    path = f"/api/targets/{target['id']}/verify"

    verifiers["dns"].ok = False
    failed = (await client.post(path, headers=CSRF)).json()
    assert (failed["state"], failed["last_error"]) == ("pending", "token not found")

    verifiers["dns"].ok = True
    verified = (await client.post(path, headers=CSRF)).json()
    assert verified["state"] == "verified" and verified["verified_at"]

    verifiers["dns"].ok = False
    once = (await client.post(path, headers=CSRF)).json()
    assert (once["state"], once["failures"]) == ("verified", 1)
    twice = (await client.post(path, headers=CSRF)).json()
    assert (twice["state"], twice["failures"]) == ("lapsed", 2)
    assert (await _audit(admin_engine, workspace_id)).count("target.verify") == 4


async def test_intrusive_flag_and_delete_are_audited(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    target = (await _create(client, kind="domain", value="a.example", method="dns")).json()
    path = f"/api/targets/{target['id']}"

    on = await client.patch(path, json={"intrusive": True, "pacing": "standard"}, headers=CSRF)
    assert on.status_code == 200, on.text
    assert (on.json()["intrusive"], on.json()["pacing"]) == (True, "standard")
    # One row per change: the flag under its own name, pacing as an update.
    assert (await client.patch(path, json={"pacing": "gentle"}, headers=CSRF)).status_code == 200
    assert (await client.patch(path, json={"intrusive": False}, headers=CSRF)).status_code == 200
    assert (await client.delete(path, headers=CSRF)).status_code == 204
    assert (await client.get(path)).status_code == 404

    assert await _audit(admin_engine, workspace_id) == [
        "target.create",
        "target.intrusive_on",
        "target.update",
        "target.intrusive_off",
        "target.delete",
    ]


async def test_unknown_or_malformed_id_is_404(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    assert (await client.get("/api/targets/not-a-uuid")).status_code == 404
    missing = f"/api/targets/{uuid.uuid4()}"
    assert (await client.get(missing)).status_code == 404
    assert (await client.post(missing + "/verify", headers=CSRF)).status_code == 404
    assert (await client.delete(missing, headers=CSRF)).status_code == 404
