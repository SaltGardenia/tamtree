"""Knowledge bases that read an existing collection (knowledge indexing Phase 6,
ADR D3 attached collections): attaching checks before it saves, search reads
through the mapping, and nothing writes to the collection."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_ai.embeddings import FAKE_EMBED_DIMS, fake_embedding
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.app import create_app
from tamtree_server.auth import AuthDeps
from tamtree_server.crypto import EnvelopeCrypto
from tamtree_server.knowledge_api import knowledge_router
from tamtree_server.knowledge_attached import refuse_attached
from tamtree_server.v1 import V1Deps
from tamtree_testkit.vectorstore import api_memory_backing, install_memory_store

CSRF = {"X-Tamtree-Client": "studio"}
#: A fixed document id: parametrize ids must match across xdist workers.
_DOC = "01980000-0000-7000-8000-0000000000d3"

#: The foreign collection: made by "some other tool", with its own payload.
POINTS: list[tuple[str, list[float], dict[str, Any]]] = [
    (
        "p1",
        fake_embedding("how long do refunds take"),
        {"body": "Refunds take five days.", "heading": "Refunds", "team": "support"},
    ),
    (
        "p2",
        fake_embedding("is shipping free"),
        {"body": "Shipping is free over 50.", "heading": "Shipping", "team": "sales"},
    ),
]

#: Write routes an attached base may still take: none of them touch the store.
WRITABLE_WHEN_ATTACHED = {
    ("PATCH", "/api/knowledge-bases/{kb_id}"),  # name, description, search tuning
    ("DELETE", "/api/knowledge-bases/{kb_id}"),  # forgets it; never drops the collection
    ("POST", "/api/knowledge-bases/{kb_id}/publish"),
    ("POST", "/api/knowledge-bases/{kb_id}/health"),
    ("POST", "/api/knowledge-bases/{kb_id}/search"),
    ("POST", "/api/knowledge-bases/{kb_id}/answer"),
    ("POST", "/api/knowledge-bases/{kb_id}/test-questions"),
    ("DELETE", "/api/knowledge-bases/{kb_id}/test-questions/{question_id}"),
    ("POST", "/api/knowledge-bases/{kb_id}/test-questions/run"),
}


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
            # Search builds a model resolver, which needs one; the query's
            # embedding itself is stubbed in the test that searches.
            crypto=EnvelopeCrypto(b"\x0d" * 32),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="d3-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(ws_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    from tamtree_server import vector_store_connections
    from tamtree_testkit.vectorstore import current_memory_store

    # The width check embeds a text; the fake model's width, without a key.
    async def width(*_: Any) -> tuple[int | None, str]:
        return FAKE_EMBED_DIMS, ""

    monkeypatch.setattr(vector_store_connections, "embedding_width", width)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=ws_app), base_url="http://test")
    registered = await client.post(
        "/api/auth/register",
        json={
            "name": "Attach Tester",
            "email": f"attach-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert registered.status_code == 201, registered.text
    current_memory_store().add_foreign_collection("handbook", FAKE_EMBED_DIMS, POINTS)
    yield client
    await client.aclose()


async def _attach(api: httpx.AsyncClient, **attached: Any) -> httpx.Response:
    return await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": f"Handbook {uuid.uuid4().hex[:6]}",
            "embed_profile": "fake",
            "mode": "attached",
            "attached": {
                "collection": "handbook",
                "text_field": "body",
                "title_field": "heading",
                "metadata_fields": ["team"],
                **attached,
            },
        },
        headers=CSRF,
    )


async def test_attaching_checks_the_collection_and_saves_the_mapping(
    api: httpx.AsyncClient,
) -> None:
    created = await _attach(api)
    assert created.status_code == 201, created.text
    kb = created.json()
    assert kb["mode"] == "attached"
    assert kb["attached"]["collection"] == "handbook"
    assert kb["attached"]["text_field"] == "body"
    assert kb["distance_metric"] == "cosine"  # the collection's, not a default


@pytest.mark.parametrize(
    ("attached", "says"),
    [
        ({"collection": "nowhere"}, "no collection 'nowhere'"),
        ({"text_field": "content"}, "no field 'content'"),
        ({"vector": "dense"}, "no vector 'dense'"),
    ],
)
async def test_an_attach_that_could_never_search_is_refused(
    api: httpx.AsyncClient, attached: dict[str, str], says: str
) -> None:
    refused = await _attach(api, **attached)
    assert refused.status_code == 422, refused.text
    assert says in refused.json()["error"]["message"]


async def test_a_model_of_another_width_is_refused(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tamtree_server import vector_store_connections

    async def wider(*_: Any) -> tuple[int | None, str]:
        return FAKE_EMBED_DIMS * 2, ""

    monkeypatch.setattr(vector_store_connections, "embedding_width", wider)
    refused = await _attach(api)
    assert refused.status_code == 422
    message = refused.json()["error"]["message"]
    assert str(FAKE_EMBED_DIMS * 2) in message and str(FAKE_EMBED_DIMS) in message


async def test_search_reads_the_collection_through_the_mapping(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tamtree_server.knowledge_providers import VectorStoreProvider

    # The question embedded by the fake model, without a model credential.
    async def embed(
        self: object, workspace_id: str, profile: str, query: str, **_: Any
    ) -> list[float]:
        return fake_embedding(query)

    monkeypatch.setattr(VectorStoreProvider, "_embed_query", embed)
    kb = (await _attach(api)).json()
    found = await api.post(
        f"/api/knowledge-bases/{kb['id']}/search",
        json={"query": "how long do refunds take"},
        headers=CSRF,
    )
    assert found.status_code == 200, found.text
    body = found.json()
    top = body["chunks"][0]
    assert top["text"] == "Refunds take five days."
    assert top["metadata"]["title"] == "Refunds"
    assert top["metadata"]["team"] == "support"
    # Hybrid was the base's setting; it ran dense-only, and says so.
    assert "attached:dense-only" in (body["used"]["degraded"] or "")


@pytest.mark.parametrize(
    ("method", "path", "json"),
    [
        ("POST", "/documents", {"source_kind": "upload", "text": "x", "filename": "x.txt"}),
        ("POST", "/documents/preview", {"source_kind": "upload", "text": "x", "filename": "x.csv"}),
        ("POST", "/split-preview", {"content_base64": "eA==", "filename": "x.txt"}),
        ("POST", "/reindex", None),
        ("POST", "/rebuild", None),
        ("POST", "/rebuild/swap", None),
        ("POST", "/rebuild/cancel", None),
        ("POST", "/sync", None),
        ("POST", "/golden-set", {}),
        ("DELETE", f"/documents/{_DOC}", None),
        ("POST", f"/documents/{_DOC}/reingest", None),
        ("POST", f"/documents/{_DOC}/cancel", None),
        ("PATCH", f"/documents/{_DOC}", {"tags": ["x"]}),
    ],
)
async def test_every_write_to_an_attached_base_is_refused(
    api: httpx.AsyncClient, method: str, path: str, json: dict[str, Any] | None
) -> None:
    kb = (await _attach(api)).json()
    response = await api.request(
        method, f"/api/knowledge-bases/{kb['id']}{path}", json=json, headers=CSRF
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "attached_read_only"


async def test_its_model_and_store_cannot_be_changed_but_its_name_can(
    api: httpx.AsyncClient,
) -> None:
    kb = (await _attach(api)).json()
    url = f"/api/knowledge-bases/{kb['id']}"
    refused = await api.patch(url, json={"embed_profile": "other"}, headers=CSRF)
    assert refused.status_code == 409
    renamed = await api.patch(url, json={"name": "Company handbook"}, headers=CSRF)
    assert renamed.status_code == 200, renamed.text


async def test_deleting_it_leaves_the_collection_alone(api: httpx.AsyncClient) -> None:
    from tamtree_testkit.vectorstore import current_memory_store

    kb = (await _attach(api)).json()
    deleted = await api.delete(f"/api/knowledge-bases/{kb['id']}", headers=CSRF)
    assert deleted.status_code == 204
    info = await current_memory_store().describe_collection("ws", "handbook")
    assert info is not None and info.count == len(POINTS)


async def test_the_connection_lists_and_describes_what_it_could_attach(
    api: httpx.AsyncClient,
) -> None:
    backing = await api_memory_backing(api)
    base = f"/api/vector-store-connections/{backing['vector_store_connection_id']}/collections"
    listed = await api.get(base, headers=CSRF)
    assert listed.status_code == 200 and "handbook" in listed.json()["items"]
    described = await api.get(f"{base}/handbook", headers=CSRF)
    assert described.status_code == 200
    assert described.json()["dim"] == FAKE_EMBED_DIMS
    assert {"body", "heading", "team"} <= set(described.json()["fields"])
    missing = await api.get(f"{base}/nowhere", headers=CSRF)
    assert missing.status_code == 404


def test_every_knowledge_write_route_refuses_attached_bases_or_is_listed() -> None:
    """ADR D3's rule as a test: a write route added later either declares the
    read-only guard or is named above as one that never touches the store."""
    unguarded = []
    for route in knowledge_router.routes:
        if not isinstance(route, APIRoute) or "{kb_id}" not in route.path:
            continue
        for method in (route.methods or set()) & {"POST", "PATCH", "PUT", "DELETE"}:
            path = route.path
            guarded = any(dep.call is refuse_attached for dep in route.dependant.dependencies)
            if not guarded and (method, path) not in WRITABLE_WHEN_ATTACHED:
                unguarded.append(f"{method} {path}")
    assert unguarded == [], f"write routes with no attached-KB decision: {unguarded}"


async def test_an_attached_base_is_browsed_a_page_at_a_time(api: httpx.AsyncClient) -> None:
    """The chunk browser for a collection with no document rows: its points,
    read through the mapping, paged by the store's own cursor."""
    kb = (await _attach(api)).json()
    url = f"/api/knowledge-bases/{kb['id']}/attached/points"
    first = await api.get(url, params={"limit": 1}, headers=CSRF)
    assert first.status_code == 200, first.text
    page = first.json()
    assert len(page["items"]) == 1 and page["next_cursor"]
    rest = (await api.get(url, params={"cursor": page["next_cursor"]}, headers=CSRF)).json()
    texts = {item["text"] for item in page["items"] + rest["items"]}
    assert texts == {"Refunds take five days.", "Shipping is free over 50."}
    assert rest["next_cursor"] is None
    assert {item["metadata"].get("title") for item in page["items"] + rest["items"]} == {
        "Refunds",
        "Shipping",
    }


async def test_a_managed_base_is_not_browsed_as_attached(api: httpx.AsyncClient) -> None:
    created = await api.post(
        "/api/knowledge-bases",
        json={**await api_memory_backing(api), "name": "Managed", "embed_profile": "fake"},
        headers=CSRF,
    )
    response = await api.get(
        f"/api/knowledge-bases/{created.json()['id']}/attached/points", headers=CSRF
    )
    assert response.status_code == 409
