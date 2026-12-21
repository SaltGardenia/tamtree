"""sheet-records: `POST /api/records/inspect`, the Records steps' panel lookup."""

import uuid
from collections.abc import AsyncIterator, Mapping
from typing import Any, ClassVar

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk import (
    ExecutionContext,
    RecordColumn,
    RecordMarker,
    RecordQuery,
    RecordSourceError,
)
from tamtree_plugin_sdk.groups import GROUP_RECORD_SOURCES
from tamtree_plugin_sdk.testing import InMemoryRecordSource
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.platform.app import create_app
from tamtree_server.records import api as records_api
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


class TabbedSource(InMemoryRecordSource):
    """The in-memory source plus a `lists` lookup, as a spreadsheet has tabs."""

    async def lists(self, ctx: ExecutionContext, location: Mapping[str, Any]) -> list[str]:
        return ["videos", "archive"]


class ConnectedSource(InMemoryRecordSource):
    """Needs a connection, and checks the lookup handed it the stored one."""

    name: ClassVar[str] = "connected"
    credential_types: ClassVar[tuple[str, ...]] = ("google_service_account",)

    async def schema(self, ctx: ExecutionContext, location: Mapping[str, Any]) -> Any:
        fields = await ctx.credential("google_service_account")
        if fields.get("service_account_json") != "{}":
            raise RecordSourceError("Share it with bot@example.com as an Editor.")
        return await super().schema(ctx, location)


def _videos() -> TabbedSource:
    source = TabbedSource(
        {
            "videos": [
                {"Title": "Coffee", "Status": "TODO", "Order": 2},
                {"Title": "Tea", "Status": "DONE", "Order": 1},
                {"Title": "Cocoa", "Status": "TODO", "Order": 1},
            ]
        },
        columns={
            "videos": [
                RecordColumn(name="Title"),
                RecordColumn(name="Status", type="choice", choices=["TODO", "DONE"]),
                RecordColumn(name="Order", type="number"),
            ]
        },
    )
    return source


SOURCE = _videos()


@pytest.fixture
def app(app_engine: AsyncEngine) -> FastAPI:
    crypto = EnvelopeCrypto(b"\x0b" * 32)
    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    global SOURCE
    SOURCE = _videos()
    registry.register(GROUP_RECORD_SOURCES, "memory", SOURCE, plugin="test")
    registry.register(
        GROUP_RECORD_SOURCES, "connected", ConnectedSource({"t": [{"a": 1}]}), plugin="test"
    )
    records_api._cache.clear()
    return create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4()), crypto=crypto),
        auth=AuthDeps(db=app_engine, jwt_secret="records-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        register = await api.post(
            "/api/auth/register",
            json={
                "name": "Records Tester",
                "email": f"rec-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield api


async def _inspect(api: httpx.AsyncClient, **body: Any) -> dict[str, Any]:
    response = await api.post(
        "/api/records/inspect",
        json={"source": "memory", "location": {"table": "videos"}, **body},
        headers=CSRF,
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


async def test_it_lists_tabs_columns_and_the_next_records(client: httpx.AsyncClient) -> None:
    out = await _inspect(
        client,
        filters=[{"column": "Status", "value": "TODO"}],
        sort=[{"column": "Order"}],
    )
    assert out["lists"] == ["videos", "archive"]
    assert [c["name"] for c in out["columns"]] == ["Title", "Status", "Order"]
    assert out["columns"][1]["choices"] == ["TODO", "DONE"]
    assert out["matched"] == 2
    assert [r["fields"]["Title"] for r in out["preview"]] == ["Cocoa", "Coffee"]
    assert out["error"] is None


async def test_a_held_record_is_flagged(client: httpx.AsyncClient) -> None:
    ctx: Any = None
    (cocoa,) = [
        r
        for r in await SOURCE.find(ctx, {"table": "videos"}, RecordQuery())
        if r.fields["Title"] == "Cocoa"
    ]
    await SOURCE.update(ctx, cocoa.ref, {}, marker=RecordMarker(claimed_by="run-x"))
    out = await _inspect(client, filters=[{"column": "Status", "value": "TODO"}])
    held = {r["fields"]["Title"]: r["held"] for r in out["preview"]}
    assert held == {"Coffee": False, "Cocoa": True}


async def test_an_expression_condition_is_left_out_and_counted(client: httpx.AsyncClient) -> None:
    out = await _inspect(
        client,
        filters=[
            {"column": "Status", "value": "TODO"},
            {"column": "Title", "value": "{{ $json.title }}"},
        ],
    )
    assert out["skipped_filters"] == 1
    assert out["matched"] == 2


async def test_a_refusal_is_a_sentence_not_a_4xx(client: httpx.AsyncClient) -> None:
    out = await _inspect(client, location={"table": "missing"})
    assert out["error"] == "there is no table 'missing'"


async def test_the_lookup_reads_with_the_stored_connection(client: httpx.AsyncClient) -> None:
    created = await client.post(
        "/api/credentials",
        json={
            "name": "bot",
            "type": "google_service_account",
            "data": {"service_account_json": "{}"},
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    out = await _inspect(
        client, source="connected", credential_id=created.json()["id"], location={"table": "t"}
    )
    assert out["error"] is None and out["matched"] == 1


async def test_a_connection_of_the_wrong_type_is_refused(client: httpx.AsyncClient) -> None:
    created = await client.post(
        "/api/credentials",
        json={"name": "slack", "type": "slack_api", "data": {"token": "x"}},
        headers=CSRF,
    )
    response = await client.post(
        "/api/records/inspect",
        json={
            "source": "connected",
            "credential_id": created.json()["id"],
            "location": {"table": "t"},
        },
        headers=CSRF,
    )
    assert response.status_code == 422


async def test_an_unknown_source_is_refused(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/records/inspect", json={"source": "airtable", "location": {}}, headers=CSRF
    )
    assert response.status_code == 422
