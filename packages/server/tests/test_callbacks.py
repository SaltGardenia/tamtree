"""Accept suite, server side: the signing recipe, a flow's
callback config on `/v1`, and `HttpOutputDeliverer` against real Postgres on
the worker's engine role.

The deliverer is driven directly, with a recording receiver standing in for
the app's endpoint. That the workflow starts a delivery at the right moments
is the engine's half, in `packages/engine/tests/test_callbacks_workflow.py`.
"""

import json
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import DeliveryRequest
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.http_client import SafeHttpClient
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.platform.callbacks import HttpOutputDeliverer, sign, verify
from tamtree_server.platform.settings import Settings
from tamtree_server.runs.callback_delivery import _aad
from tamtree_server.v1.api import V1Deps
from temporalio.exceptions import ApplicationError

from .test_v1_app_surface import _headers, _register, _seed_listed_run, _seed_published_flow

ROOT_KEY = b"\x07" * 32
NOW = 1_789_012_800


@pytest.fixture
def crypto() -> EnvelopeCrypto:
    return EnvelopeCrypto(ROOT_KEY)


@pytest.fixture
def ws_app(app_engine: AsyncEngine, crypto: EnvelopeCrypto) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),  # decoy: the key decides
            object_store=InMemoryObjectStore(),
            crypto=crypto,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="callbacks-secret-0123456789abcdef"),
    )


@pytest.fixture
async def v1(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=ws_app), base_url="http://test"
    ) as client:
        yield client


@pytest.fixture
async def tenant(ws_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    studio, workspace_id = await _register(ws_app)
    try:
        yield studio, workspace_id
    finally:
        await studio.aclose()


# -- the recipe ---------------------------------------------------------------


def test_the_recipe_verifies_what_it_signed_and_nothing_else() -> None:
    body = b'{"event":"run.completed"}'
    signature = sign("whsec_a", NOW, body)
    assert verify("whsec_a", timestamp=str(NOW), signature=signature, body=body, now=NOW + 10)
    # A tampered body, the wrong secret, a stale or a garbled timestamp all fail.
    assert not verify("whsec_a", timestamp=str(NOW), signature=signature, body=body + b" ", now=NOW)
    assert not verify("whsec_b", timestamp=str(NOW), signature=signature, body=body, now=NOW)
    assert not verify("whsec_a", timestamp=str(NOW), signature=signature, body=body, now=NOW + 301)
    assert not verify("whsec_a", timestamp="soon", signature=signature, body=body, now=NOW)


def test_the_documented_example_is_what_we_send() -> None:
    """`https://docs.tamtree.io/developer-guide/connect/api/` shows this exact value; if it
    drifts, a customer
    checking their implementation against the docs gets a false failure."""
    assert (
        sign("whsec_example", NOW, b'{"event":"run.completed"}')
        == "sha256=210ad583aa738fbe5e6aea5d7332d36e6de998f26a615cd7dbc54077393b3758"
    )


# -- /v1/flows/{id}/callback ------------------------------------------------------


async def test_a_callback_shows_its_secret_once(
    v1: httpx.AsyncClient, tenant: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    studio, workspace_id = tenant
    flow_id = await _seed_published_flow(admin_engine, workspace_id)
    headers = await _headers(studio, "write:flows")
    route = f"/v1/flows/{flow_id}/callback"

    created = await v1.put(route, json={"url": "https://93.184.216.34/hook"}, headers=headers)
    assert created.status_code == 200, created.text
    assert created.json()["secret"].startswith("whsec_")
    assert created.json()["enabled"] is True

    changed = await v1.put(
        route, json={"url": "https://93.184.216.34/v2", "enabled": False}, headers=headers
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["secret"] is None  # kept, and never shown again
    assert changed.json()["url"] == "https://93.184.216.34/v2"

    read = (await v1.get(route, headers=headers)).json()
    assert read["secret"] is None and read["enabled"] is False


async def test_rotating_replaces_the_secret_and_delete_removes_the_callback(
    v1: httpx.AsyncClient, tenant: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    studio, workspace_id = tenant
    flow_id = await _seed_published_flow(admin_engine, workspace_id)
    headers = await _headers(studio, "write:flows")
    route = f"/v1/flows/{flow_id}/callback"
    first = (
        await v1.put(route, json={"url": "https://93.184.216.34/hook"}, headers=headers)
    ).json()["secret"]

    rotated = await v1.post(f"{route}/rotate", headers=headers)
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["secret"].startswith("whsec_")
    assert rotated.json()["secret"] != first

    assert (await v1.delete(route, headers=headers)).status_code == 204
    assert (await v1.get(route, headers=headers)).status_code == 404
    assert (await v1.post(f"{route}/rotate", headers=headers)).status_code == 404


async def test_a_private_destination_is_refused(
    ws_app: FastAPI,
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    """A callback URL is a customer-supplied destination, so the
    worker's private-range refusal applies when it is set, not only when it
    is first used."""
    ws_app.state.settings = Settings(TAMTREE_EGRESS_BLOCK_PRIVATE=True)  # type: ignore[call-arg]
    studio, workspace_id = tenant
    flow_id = await _seed_published_flow(admin_engine, workspace_id)
    headers = await _headers(studio, "write:flows")
    for url in (
        "http://127.0.0.1:8000/hook",
        "https://10.0.0.5/hook",
        "http://169.254.169.254/latest/meta-data",
        "ftp://93.184.216.34/hook",
        "not a url",
    ):
        response = await v1.put(f"/v1/flows/{flow_id}/callback", json={"url": url}, headers=headers)
        assert response.status_code == 422, f"{url}: {response.text}"
        assert response.json()["error"]["code"] == "validation_error"


async def test_callback_config_needs_write_flows_and_stays_in_its_workspace(
    ws_app: FastAPI,
    v1: httpx.AsyncClient,
    tenant: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    studio, _ = tenant
    other_studio, other_workspace = await _register(ws_app)
    await other_studio.aclose()
    foreign = await _seed_published_flow(admin_engine, other_workspace)
    route = f"/v1/flows/{foreign}/callback"

    reader = await _headers(studio, "read:runs")
    assert (await v1.get(route, headers=reader)).status_code == 403

    writer = await _headers(studio, "write:flows")
    for response in (
        await v1.put(route, json={"url": "https://93.184.216.34/hook"}, headers=writer),
        await v1.get(route, headers=writer),
        await v1.delete(route, headers=writer),
        await v1.get("/v1/flows/not-a-uuid/callback", headers=writer),
    ):
        assert response.status_code == 404, response.text


# -- the deliverer ------------------------------------------------------------------


class _Receiver:
    """The app's endpoint: records each POST, answers from `statuses`
    (the last one repeats)."""

    def __init__(self, *statuses: int) -> None:
        self.posts: list[tuple[str, bytes, dict[str, str]]] = []
        self._statuses = list(statuses or (200,))

    def factory(self) -> Callable[[], SafeHttpClient]:
        return cast(Callable[[], SafeHttpClient], lambda: self)

    async def __aenter__(self) -> "_Receiver":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def post(self, url: str, *, content: bytes, headers: dict[str, str]) -> httpx.Response:
        self.posts.append((url, content, headers))
        status = self._statuses.pop(0) if len(self._statuses) > 1 else self._statuses[0]
        return httpx.Response(status)


async def _world(
    admin_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
    *,
    status: str = "succeeded",
    url: str | None = "https://93.184.216.34/hook",
    enabled: bool = True,
) -> tuple[str, str, str, str]:
    """A workspace, a flow, one run in `status`, and (unless `url` is None)
    the flow's callback. Returns (workspace, flow, run, secret)."""
    workspace_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": workspace_id, "slug": f"callbacks-{workspace_id[:8]}"},
        )
    flow_id = await _seed_published_flow(admin_engine, workspace_id)
    run_id = await _seed_listed_run(admin_engine, workspace_id, flow_id, status=status)
    secret = "whsec_test-secret"
    if url is not None:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO flow_callbacks"
                    " (flow_id, workspace_id, url, secret_ciphertext, enabled)"
                    " VALUES (:flow, :ws, :url, :secret, :enabled)"
                ),
                {
                    "flow": flow_id,
                    "ws": workspace_id,
                    "url": url,
                    "secret": await crypto.encrypt(
                        conn, workspace_id, secret, aad=_aad(workspace_id, flow_id)
                    ),
                    "enabled": enabled,
                },
            )
    return workspace_id, flow_id, run_id, secret


def _request(event: str, workspace_id: str, flow_id: str) -> dict[str, Any]:
    return DeliveryRequest.model_validate(
        {"event": event, "workspace_id": workspace_id, "flow_id": flow_id}
    ).model_dump()


def _deliverer(
    engine: AsyncEngine, crypto: EnvelopeCrypto, receiver: _Receiver
) -> HttpOutputDeliverer:
    return HttpOutputDeliverer(
        engine, crypto, block_private=True, client_factory=receiver.factory(), clock=lambda: NOW
    )


async def test_a_finished_run_is_posted_signed_and_only_once(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    """The accept: an activity retried after a successful send (the worker
    died before reporting back) must not POST again."""
    ws, flow, run, secret = await _world(admin_engine, crypto)
    receiver = _Receiver(200)
    deliverer = _deliverer(engine_role_engine, crypto, receiver)
    key = f"{run}:completed"

    await deliverer.deliver(run, key, _request("run.completed", ws, flow))
    await deliverer.deliver(run, key, _request("run.completed", ws, flow))  # the retry

    [(url, body, headers)] = receiver.posts
    assert url == "https://93.184.216.34/hook"
    assert headers["X-Tamtree-Event"] == "run.completed"
    assert headers["X-Tamtree-Delivery"] == key
    assert verify(
        secret,
        timestamp=headers["X-Tamtree-Timestamp"],
        signature=headers["X-Tamtree-Signature"],
        body=body,
        now=NOW,
    )
    payload = json.loads(body)
    assert payload["event"] == "run.completed"
    assert payload["run"]["id"] == run and payload["run"]["status"] == "succeeded"
    assert payload["approval"] is None


async def test_a_receiver_error_is_retried_and_not_recorded(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    ws, flow, run, _ = await _world(admin_engine, crypto)
    receiver = _Receiver(503, 200)
    deliverer = _deliverer(engine_role_engine, crypto, receiver)
    key = f"{run}:completed"

    with pytest.raises(ApplicationError) as failed:
        await deliverer.deliver(run, key, _request("run.completed", ws, flow))
    assert failed.value.type == "callback.delivery_failed"
    assert failed.value.non_retryable is False

    await deliverer.deliver(run, key, _request("run.completed", ws, flow))
    assert len(receiver.posts) == 2  # the failure did not count as sent


async def test_a_private_destination_is_refused_for_good(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    """At send time, through the real `SafeHttpClient`. DNS can
    change after a URL was accepted, so the check at config time is not the
    last word. Retrying cannot fix a refusal, so it is final."""
    ws, flow, run, _ = await _world(admin_engine, crypto, url="http://10.0.0.5/hook")
    deliverer = HttpOutputDeliverer(engine_role_engine, crypto, block_private=True)
    with pytest.raises(ApplicationError) as refused:
        await deliverer.deliver(run, f"{run}:completed", _request("run.completed", ws, flow))
    assert refused.value.type == "callback.egress_refused"
    assert refused.value.non_retryable is True


async def test_a_park_is_posted_with_what_the_gate_asks(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    """Enough to render the gate without a second call. The item is the
    one `GET /v1/approvals` lists."""
    ws, flow, run, _ = await _world(admin_engine, crypto, status="awaiting_human")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO run_events (workspace_id, run_id, seq, event, payload)"
                " VALUES (:ws, :run, 1, 'awaiting_human', CAST(:payload AS jsonb))"
            ),
            {
                "ws": ws,
                "run": run,
                "payload": json.dumps(
                    {
                        "event": "awaiting_human",
                        "kind": "approval",
                        "prompt": "Approve the refund?",
                        "payload": {
                            "node_id": "ap",
                            "message": "Customer c_42 asks for $40 back.",
                            "timeout_s": 3600,
                            "on_timeout": "reject",
                        },
                    }
                ),
            },
        )
    receiver = _Receiver(200)
    await _deliverer(engine_role_engine, crypto, receiver).deliver(
        run, f"{run}:awaiting_human:ap", _request("run.awaiting_human", ws, flow)
    )
    [(_, body, headers)] = receiver.posts
    assert headers["X-Tamtree-Event"] == "run.awaiting_human"
    approval = json.loads(body)["approval"]
    assert approval["run_id"] == run
    assert approval["node_id"] == "ap"
    assert approval["headline"] == "Approve the refund?"
    assert approval["context"] == "Customer c_42 asks for $40 back."
    assert approval["on_timeout"] == "reject"
    assert approval["expires_at"] is not None


async def test_a_park_already_answered_is_not_sent(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    """A park delivery that got through only after the run moved on would
    land after the run's final callback. It is dropped instead."""
    ws, flow, run, _ = await _world(admin_engine, crypto, status="succeeded")
    receiver = _Receiver(200)
    await _deliverer(engine_role_engine, crypto, receiver).deliver(
        run, f"{run}:awaiting_human:ap", _request("run.awaiting_human", ws, flow)
    )
    assert receiver.posts == []


async def test_no_callback_or_a_disabled_one_sends_nothing(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    receiver = _Receiver(200)
    deliverer = _deliverer(engine_role_engine, crypto, receiver)
    for world in (
        await _world(admin_engine, crypto, url=None),
        await _world(admin_engine, crypto, enabled=False),
    ):
        ws, flow, run, _ = world
        assert await deliverer.has_callback(ws, flow) is False
        await deliverer.deliver(run, f"{run}:completed", _request("run.completed", ws, flow))
    assert receiver.posts == []

    ws, flow, _, _ = await _world(admin_engine, crypto)
    assert await deliverer.has_callback(ws, flow) is True
