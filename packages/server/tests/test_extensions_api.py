"""G9 — `GET /api/extensions` + the generic probe (§17.8).

One listing, two tiers, tier-labelled. The point of the endpoint is that nothing
here is vendor-specific: the same assertions would hold for a store nobody has
written yet, because what the API returns is the manifest.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any, ClassVar

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRefusedError, PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_kernel.svg_icon import validate_icon
from tamtree_plugin_sdk import (
    AdapterCapabilities,
    CredentialRequirement,
    ExtensionManifest,
    HttpOperationSpec,
    HttpResponseSpec,
    LoadOptionsSpec,
    ParamField,
)
from tamtree_plugin_sdk.groups import (
    GROUP_CREDENTIAL_PROVIDERS,
    GROUP_EMBEDDING_PROVIDERS,
    GROUP_KNOWLEDGE_SOURCES,
    GROUP_NODES,
    GROUP_VECTOR_STORES,
)
from tamtree_plugin_sdk.tiers import SUPPORTED_TIERS
from tamtree_server.app import create_app
from tamtree_server.auth import AuthDeps
from tamtree_server.credentials import EnvelopeEncryptionProvider
from tamtree_server.credentials import configure as configure_credentials
from tamtree_server.crypto import EnvelopeCrypto
from tamtree_server.host_services import ServerHostServices
from tamtree_server.scaffold import ScaffoldError
from tamtree_server.scaffold_extension import (
    render_declarative_extension_scaffold,
    render_plugin_scaffold,
)
from tamtree_server.settings import Settings
from tamtree_server.v1 import V1Deps
from tamtree_testkit.vectorstore import install_memory_store

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x07" * 32
PUBLIC_URL = "http://test.local"

SOURCE_SPEC: dict[str, Any] = {
    "kind": "acme-tickets",
    "display_name": "Acme Tickets",
    "description": "Tickets from the Acme API.",
    "params": [{"name": "project", "label": "Project", "type": "string", "required": True}],
    "credentials": [{"type": "api_key"}],
    "operation": {
        "url": "https://api.acme.example/tickets",
        "auth": {"kind": "bearer", "credential_field": "api_key"},
        "response": {"record_path": "data.items"},
    },
    "records": {"id_key": "id", "embed_keys": ["subject"]},
}


# -- fixture extensions --------------------------------------------------------


class _ProbeableStore:
    """A bring-your-own store with a full manifest and a working probe."""

    name: ClassVar[str] = "acmevector"
    capabilities = AdapterCapabilities(native_hybrid=True, native_keyword=False)
    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="acmevector",
        display_name="AcmeVector",
        description="Acme's hosted vector store.",
        group_label="Bring your own",
        badges=["remote hybrid"],
        params=[ParamField(name="endpoint", label="Endpoint", type="string", required=True)],
        credentials=[CredentialRequirement(type="api_key")],
        supports_probe=True,
    )

    probes: ClassVar[list[dict[str, Any]]] = []

    async def probe(
        self, config: dict[str, Any], *, credential: dict[str, str] | None
    ) -> dict[str, Any]:
        _ProbeableStore.probes.append({"config": config, "credential": credential})
        return {"ok": True, "detail": "connected", "capabilities": {"native_hybrid": True}}

    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None: ...
    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Any]) -> None: ...
    async def delete(self, workspace_id: str, kb_id: str, **kwargs: Any) -> None: ...
    async def dense_search(self, *args: Any, **kwargs: Any) -> list[Any]:
        return []

    async def keyword_search(self, *args: Any, **kwargs: Any) -> list[Any]:
        return []

    async def hybrid_search(self, *args: Any, **kwargs: Any) -> list[Any]:
        return []


class _UndeclaredStore(_ProbeableStore):
    """No `ExtensionManifest` — an extension written before G2 existed."""

    name: ClassVar[str] = "legacyvector"
    manifest = None  # type: ignore[assignment]
    capabilities = AdapterCapabilities(native_hybrid=False, native_keyword=False)


class _RegionStore(_ProbeableStore):
    """A *code* extension whose manifest declares a `load_options` dropdown.

    The tier-blindness case (H5): `load_options` is manifest vocabulary, not
    declarative-tier vocabulary, and an endpoint that served only the declarative
    tier would make the spec a second-class citizen of its own field type.
    """

    name: ClassVar[str] = "regionvector"

    def __init__(self, url: str) -> None:
        self.manifest = ExtensionManifest(  # type: ignore[misc]
            name="regionvector",
            display_name="RegionVector",
            supports_probe=False,
            params=[
                ParamField(
                    name="region",
                    label="Region",
                    type="options",
                    load_options=LoadOptionsSpec(
                        operation=HttpOperationSpec(
                            url=url, response=HttpResponseSpec(record_path="rows")
                        ),
                        value_key="key",
                        label_key="title",
                    ),
                )
            ],
        )

    probe = None  # type: ignore[assignment]


class _LocalEmbedder:
    name: ClassVar[str] = "localonnx"
    dim: ClassVar[int] = 384

    async def embed(self, texts: Any) -> list[list[float]]:
        return [[0.0] * self.dim for _ in texts]


@pytest.fixture
def crypto() -> EnvelopeCrypto:
    return EnvelopeCrypto(ROOT_KEY)


@pytest.fixture
def registry(app_engine: AsyncEngine, crypto: EnvelopeCrypto) -> PluginRegistry:
    host = ServerHostServices(settings=Settings(), engine=app_engine)
    reg = PluginRegistry(host=host)
    host.bind(reg)
    reg.discover()
    install_memory_store(reg)
    reg.register(
        GROUP_CREDENTIAL_PROVIDERS,
        "envelope",
        EnvelopeEncryptionProvider(app_engine, crypto),
        plugin="tamtree-server",
    )
    reg.register(GROUP_VECTOR_STORES, "acmevector", _ProbeableStore(), plugin="tamtree-acme")
    reg.register(GROUP_VECTOR_STORES, "legacyvector", _UndeclaredStore(), plugin="tamtree-legacy")
    reg.register(GROUP_EMBEDDING_PROVIDERS, "localonnx", _LocalEmbedder(), plugin="tamtree-acme")
    return reg


async def _disable_plugin(engine: AsyncEngine, workspace_id: str, plugin: str) -> None:
    """The `workspace_plugins` row `PATCH /api/plugins/{name}` writes. Written
    directly because these fixtures register implementations without a discovered
    `tamtree-plugin.toml`, which that route requires."""
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO workspace_plugins (workspace_id, plugin_name, enabled, updated_at)"
                " VALUES (:ws, :plugin, false, now())"
                " ON CONFLICT (workspace_id, plugin_name)"
                " DO UPDATE SET enabled = false, updated_at = now()"
            ),
            {"ws": workspace_id, "plugin": plugin},
        )


@pytest.fixture
def ext_app(
    crypto: EnvelopeCrypto,
    app_engine: AsyncEngine,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> FastAPI:
    monkeypatch.setenv("TAMTREE_PUBLIC_URL", PUBLIC_URL)
    configure_credentials(engine=app_engine, crypto=crypto)
    return create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4()), crypto=crypto),
        auth=AuthDeps(db=app_engine, jwt_secret="ext-test-secret-0123456789abcd"),
        cors_origin=PUBLIC_URL,
    )


async def _register(app: FastAPI, http: httpx.AsyncClient, label: str) -> str:
    reg = await http.post(
        "/api/auth/register",
        json={
            "name": f"Ext {label}",
            "email": f"ext-{label}-{uuid.uuid4().hex[:10]}@example.com",
            "password": "long-enough-password",
        },
        headers=CSRF,
    )
    reg.raise_for_status()
    workspace_id = str(reg.json()["workspace_id"])
    app.state.v1.workspace_id = workspace_id
    return workspace_id


@pytest.fixture
async def api(ext_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=ext_app)
    async with httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as http:
        await _register(ext_app, http, "owner")
        yield http


async def _install_declarative(
    engine: AsyncEngine,
    workspace_id: str,
    spec: dict[str, Any] | None = None,
    *,
    family: str = GROUP_KNOWLEDGE_SOURCES,
) -> None:
    payload = spec or SOURCE_SPEC
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO declarative_extensions (id, workspace_id, family, name, spec)"
                " VALUES (:id, :ws, :family, :name, CAST(:spec AS jsonb))"
            ),
            {
                "id": str(uuid7()),
                "ws": workspace_id,
                "family": family,
                "name": payload["kind"],
                "spec": json.dumps(payload),
            },
        )


def _by_name(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["name"]: item for item in payload["items"]}


def _current_workspace(app: FastAPI) -> str:
    """The workspace the `api` fixture registered and pinned `/v1` to."""
    return str(app.state.v1.workspace_id)


# -- listing --------------------------------------------------------------------


async def test_lists_code_extensions_with_their_manifest(api: httpx.AsyncClient) -> None:
    items = _by_name((await api.get("/api/extensions?family=vector_stores")).json())
    acme = items["acmevector"]
    assert acme["tier"] == "code"
    assert acme["declared"] is True
    assert acme["plugin"] == "tamtree-acme"
    assert acme["manifest"]["display_name"] == "AcmeVector"
    assert acme["manifest"]["params"][0]["name"] == "endpoint"
    assert acme["manifest"]["credentials"][0]["type"] == "api_key"
    # `capabilities` is the family-specific extra the manifest does not carry.
    # F2: and which optional Protocols it implements (this fake: neither).
    assert acme["capabilities"] == {
        "native_hybrid": True,
        "native_keyword": False,
        "neighbors": False,
        "full_context": False,
        # Phase 7 / ADR D3: no `for_connection`, and it cannot attach.
        "per_connection": False,
        "attach": False,
    }


async def test_an_undeclared_implementation_gets_a_synthesized_manifest(
    api: httpx.AsyncClient,
) -> None:
    """An extension predating `ExtensionManifest` is still installed and still
    usable; hiding it would make the inventory lie about what the instance has.
    `declared` is what lets an author tell the two apart."""
    items = _by_name((await api.get("/api/extensions?family=vector_stores")).json())
    legacy = items["legacyvector"]
    assert legacy["declared"] is False
    assert legacy["manifest"] == {
        "name": "legacyvector",
        "display_name": "legacyvector",
        "description": "",
        "icon": None,
        "version": 1,
        "tier": "code",
        "group_label": None,
        "badges": [],
        "params": [],
        "credentials": [],
        "supports_probe": False,
        "docs_url": None,
        "use_cases": [],
        "requires_service": None,
        "cost_hint": None,
    }


async def test_embedding_providers_report_their_width(api: httpx.AsyncClient) -> None:
    items = _by_name((await api.get("/api/extensions?family=embedding_providers")).json())
    assert items["localonnx"]["capabilities"] == {"dim": 384}


async def test_lists_declarative_extensions_alongside_code_ones(
    api: httpx.AsyncClient, ext_app: FastAPI, app_engine: AsyncEngine
) -> None:
    """The whole point: one list, distinguished only by `tier`."""
    await _install_declarative(app_engine, ext_app.state.v1.workspace_id)
    items = _by_name((await api.get("/api/extensions?family=knowledge_sources")).json())
    assert items["upload"]["tier"] == "code"
    declarative = items["acme-tickets"]
    assert declarative["tier"] == "declarative"
    assert declarative["plugin"] is None
    assert declarative["manifest"]["display_name"] == "Acme Tickets"
    assert declarative["manifest"]["params"][0]["name"] == "project"


async def test_another_workspaces_declarative_extensions_are_not_listed(
    ext_app: FastAPI, app_engine: AsyncEngine
) -> None:
    """Tenant leakage: the declarative half is workspace-scoped rows, so an
    extension installed next door must not be listable — or nameable — here."""
    transport = httpx.ASGITransport(app=ext_app)
    async with httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as neighbour:
        other_ws = await _register(ext_app, neighbour, "neighbour")
        await _install_declarative(app_engine, other_ws)

    async with httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as mine:
        await _register(ext_app, mine, "mine")
        items = _by_name((await mine.get("/api/extensions?family=knowledge_sources")).json())
    assert "acme-tickets" not in items


async def test_a_disabled_plugins_extensions_do_not_appear(
    api: httpx.AsyncClient, ext_app: FastAPI, app_engine: AsyncEngine
) -> None:
    """Same treatment `GET /v1/node-types` gives a disabled plugin's nodes:
    offering one in a picker that then refuses to save is worse than not
    offering it."""
    before = _by_name((await api.get("/api/extensions?family=vector_stores")).json())
    assert "acmevector" in before

    await _disable_plugin(app_engine, ext_app.state.v1.workspace_id, "tamtree-acme")

    after = _by_name((await api.get("/api/extensions?family=vector_stores")).json())
    assert "acmevector" not in after
    assert "localonnx" not in _by_name(
        (await api.get("/api/extensions?family=embedding_providers")).json()
    )
    # A different plugin's extensions are untouched.
    assert "legacyvector" in after


async def test_an_unknown_family_is_a_404(api: httpx.AsyncClient) -> None:
    response = await api.get("/api/extensions?family=teapots")
    assert response.status_code == 404


async def test_the_reserved_group_is_not_a_family(api: httpx.AsyncClient) -> None:
    """D9: `tamtree.model_providers` is reserved, so it is not addressable here
    either — the inventory must not imply an authoring path that does not exist."""
    assert (await api.get("/api/extensions?family=model_providers")).status_code == 404


async def test_family_omitted_returns_the_union_across_every_family(
    api: httpx.AsyncClient,
) -> None:
    """An inventory view: nothing here is per-family, so omitting `family`
    must return every family at once, each item still carrying its own."""
    payload = (await api.get("/api/extensions")).json()
    items = _by_name(payload)
    assert items["acmevector"]["family"] == "vector_stores"
    assert items["localonnx"]["family"] == "embedding_providers"
    # The reserved group is not addressable per-family (D9) and must not leak
    # into the union either. Asserted against the raw item list, not `_by_name`
    # — that dict collapses same-name items from different families, which
    # would silently hide a leaked reserved-group item sharing a name with
    # something legitimate.
    assert all(item["family"] != "model_providers" for item in payload["items"])


async def test_family_omitted_keeps_same_named_items_from_different_families(
    api: httpx.AsyncClient,
) -> None:
    """`llm` is a real built-in name under both `eval_judges` and `rerankers`
    (`LlmJudge`, `LlmReranker`) — the union must keep both rather than one
    clobbering the other, and the response must sort deterministically (by
    `(tier, name, family)`) rather than falling back to dict-iteration order
    over the `ENTRY_POINT_GROUPS` frozenset, which is not stable across
    interpreter processes."""
    payload = (await api.get("/api/extensions")).json()
    llm_items = [item for item in payload["items"] if item["name"] == "llm"]
    assert {item["family"] for item in llm_items} == {"eval_judges", "rerankers"}
    families_in_order = [item["family"] for item in llm_items]
    assert families_in_order == sorted(families_in_order)


async def test_family_omitted_matches_the_per_family_responses(
    api: httpx.AsyncClient, ext_app: FastAPI, app_engine: AsyncEngine
) -> None:
    """The per-family shape is unchanged: a union item is byte-identical to
    what its own `?family=` call already returns."""
    await _install_declarative(app_engine, ext_app.state.v1.workspace_id)
    per_family = _by_name((await api.get("/api/extensions?family=knowledge_sources")).json())
    union = _by_name((await api.get("/api/extensions")).json())
    for name, item in per_family.items():
        assert union[name] == item


async def test_requires_a_workspace(ext_app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=ext_app)
    async with httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as anon:
        assert (await anon.get("/api/extensions?family=vector_stores")).status_code == 401


# -- probe ----------------------------------------------------------------------


async def test_probe_runs_the_extensions_own_check(api: httpx.AsyncClient) -> None:
    _ProbeableStore.probes.clear()
    response = await api.post(
        "/api/extensions/vector_stores/acmevector/probe",
        json={"config": {"endpoint": "https://acme.example"}},
        headers=CSRF,
    )
    assert response.status_code == 200, response.text
    # H4 added three declarative-only fields to the shared response model. They
    # are null for a code-tier probe — it ran the extension's own check and has
    # no records to show — and the code tier's own three fields are untouched.
    assert response.json() == {
        "ok": True,
        "detail": "connected",
        "capabilities": {"native_hybrid": True},
        "status": None,
        "sample_records": None,
        "record_count_on_page": None,
        # Knowledge indexing 3.3: a vector store's `StoreProbe` fields, null
        # for a probe that reports only ok/detail — as this one does.
        "reachable": None,
        "authenticated": None,
        "version": None,
        "round_trip": None,
        "max_dims": None,
        "metrics": None,
        "keyword": None,
        "hybrid": None,
    }
    assert _ProbeableStore.probes == [
        {"config": {"endpoint": "https://acme.example"}, "credential": None}
    ]


async def test_probe_is_404_when_the_extension_does_not_declare_one(
    api: httpx.AsyncClient,
) -> None:
    """A green tick from a connection that was never tested is worse than no
    tick at all, so this is a 404 rather than a silent success."""
    response = await api.post(
        "/api/extensions/vector_stores/pgvector/probe", json={"config": {}}, headers=CSRF
    )
    assert response.status_code == 404


async def test_probe_of_an_unknown_extension_is_404(api: httpx.AsyncClient) -> None:
    response = await api.post(
        "/api/extensions/vector_stores/nosuchstore/probe", json={"config": {}}, headers=CSRF
    )
    assert response.status_code == 404


async def test_probe_with_an_unknown_credential_is_422(api: httpx.AsyncClient) -> None:
    response = await api.post(
        "/api/extensions/vector_stores/acmevector/probe",
        json={"config": {}, "credential_id": str(uuid7())},
        headers=CSRF,
    )
    assert response.status_code == 422


# -- boot-time guard ------------------------------------------------------------


def test_supports_probe_without_a_probe_is_refused_at_boot() -> None:
    """The 404 rule is only enforceable if `supports_probe` cannot lie: a
    manifest advertising a Test-connection button nothing can answer is refused
    where its author can see it."""

    class _Liar(_UndeclaredStore):
        manifest = ExtensionManifest(  # type: ignore[assignment]
            name="liar", display_name="Liar", supports_probe=True
        )
        probe = None  # type: ignore[assignment]

    registry = PluginRegistry()
    with pytest.raises(PluginRefusedError, match="supports_probe"):
        registry.register(GROUP_VECTOR_STORES, "liar", _Liar(), plugin="p")


# -- H4: probing a declarative extension ----------------------------------------


@pytest.fixture
def vendor() -> Iterator[tuple[dict[str, Any], str]]:
    """A stub vendor API. `state["payload"]` is whatever it returns next.

    A real socket rather than a fake client: the point of these tests is that a
    probe goes through `SafeHttpClient` under the egress policy, and a stub
    client would be exactly the layer that proves nothing.
    """
    state: dict[str, Any] = {"payload": {"data": {"items": []}}, "status": 200, "requests": []}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            state["requests"].append(self.path)
            body = json.dumps(state["payload"]).encode()
            self.send_response(int(state["status"]))
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    host, port = server.server_address[0], server.server_address[1]
    try:
        yield state, f"http://{host!s}:{port}/tickets"
    finally:
        server.shutdown()


def _local_spec(url: str, **overrides: Any) -> dict[str, Any]:
    """`SOURCE_SPEC` pointed at the stub, with no auth unless a test adds it."""
    spec = {
        **SOURCE_SPEC,
        "operation": {"url": url, "response": {"record_path": "data.items"}},
        "credentials": [],
        "params": [],
    }
    spec.update(overrides)
    return spec


async def test_a_declarative_extension_is_probeable(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    """The runtime is the prober (D-H3) — no `supports_probe` for an author to
    declare, and no second interpreter of the spec."""
    state, url = vendor
    state["payload"] = {"data": {"items": [{"id": 1, "subject": "a"}, {"id": 2, "subject": "b"}]}}
    await _install_declarative(app_engine, _current_workspace(ext_app), _local_spec(url))

    resp = await api.post(
        "/api/extensions/knowledge_sources/acme-tickets/probe", json={"config": {}}, headers=CSRF
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["status"] == 200
    assert body["record_count_on_page"] == 2
    assert body["sample_records"] == [{"id": 1, "subject": "a"}, {"id": 2, "subject": "b"}]


async def test_the_declarative_manifest_advertises_the_probe(
    api: httpx.AsyncClient, ext_app: FastAPI, app_engine: AsyncEngine
) -> None:
    await _install_declarative(app_engine, _current_workspace(ext_app))
    items = _by_name((await api.get("/api/extensions?family=knowledge_sources")).json())
    assert items["acme-tickets"]["manifest"]["supports_probe"] is True


async def test_a_wrong_record_path_names_the_keys_that_are_there(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    """Most of H4's value in one assertion. "Error" is useless; "you wrote
    data.items, the response has results" is the whole feature."""
    state, url = vendor
    state["payload"] = {"results": [{"id": 1}], "meta": {}}
    await _install_declarative(app_engine, _current_workspace(ext_app), _local_spec(url))

    body = (
        await api.post(
            "/api/extensions/knowledge_sources/acme-tickets/probe",
            json={"config": {}},
            headers=CSRF,
        )
    ).json()
    assert body["ok"] is False
    assert "data.items" in body["detail"]
    assert "results" in body["detail"]
    assert "meta" in body["detail"]


async def test_a_vendor_error_is_reported_with_its_status(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    state, url = vendor
    state["status"] = 503
    await _install_declarative(app_engine, _current_workspace(ext_app), _local_spec(url))

    body = (
        await api.post(
            "/api/extensions/knowledge_sources/acme-tickets/probe",
            json={"config": {}},
            headers=CSRF,
        )
    ).json()
    assert body["ok"] is False
    assert body["status"] == 503
    assert "503" in body["detail"]


async def test_an_unrenderable_template_names_the_placeholder(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    _state, url = vendor
    spec = _local_spec(
        f"{url}/{{param.project}}",
        params=[{"name": "project", "label": "Project", "type": "string", "required": True}],
    )
    await _install_declarative(app_engine, _current_workspace(ext_app), spec)

    body = (
        await api.post(
            "/api/extensions/knowledge_sources/acme-tickets/probe",
            json={"config": {}},
            headers=CSRF,
        )
    ).json()
    assert body["ok"] is False
    assert "project" in body["detail"]


async def test_a_source_that_authenticates_refuses_an_unbound_probe(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    """G8's refusal, moved to the moment the author can still fix it — otherwise
    the request goes out unauthenticated and returns a 401 to reason backwards
    from."""
    _state, url = vendor
    spec = {
        **SOURCE_SPEC,
        "params": [],
        "operation": {
            "url": url,
            "auth": {"kind": "bearer", "credential_field": "api_key"},
            "response": {"record_path": "data.items"},
        },
    }
    await _install_declarative(app_engine, _current_workspace(ext_app), spec)

    resp = await api.post(
        "/api/extensions/knowledge_sources/acme-tickets/probe", json={"config": {}}, headers=CSRF
    )
    assert resp.status_code == 422
    assert "api_key" in resp.text


async def test_the_probe_is_not_an_egress_bypass(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BC-H. This endpoint executes an author-supplied spec on the server at a
    user's request — the exact SSRF shape SEC-C1 exists for."""
    monkeypatch.setenv("TAMTREE_EGRESS_BLOCK_PRIVATE", "true")
    await _install_declarative(
        app_engine,
        _current_workspace(ext_app),
        _local_spec("http://169.254.169.254/latest/meta-data/"),
    )

    body = (
        await api.post(
            "/api/extensions/knowledge_sources/acme-tickets/probe",
            json={"config": {}},
            headers=CSRF,
        )
    ).json()
    assert body["ok"] is False
    assert "blocked" in body["detail"]
    assert body["status"] is None  # the request never left


async def test_samples_are_capped_at_five_records_with_a_marker(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    state, url = vendor
    state["payload"] = {"data": {"items": [{"id": n} for n in range(12)]}}
    await _install_declarative(app_engine, _current_workspace(ext_app), _local_spec(url))

    body = (
        await api.post(
            "/api/extensions/knowledge_sources/acme-tickets/probe",
            json={"config": {}},
            headers=CSRF,
        )
    ).json()
    assert body["record_count_on_page"] == 12
    assert len(body["sample_records"]) == 6  # 5 records + the marker
    assert body["sample_records"][-1] == "...truncated"


async def test_samples_are_capped_by_size_too(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    """Five records is not a size bound — one record can be a megabyte."""
    state, url = vendor
    state["payload"] = {"data": {"items": [{"id": n, "blob": "x" * 9000} for n in range(3)]}}
    await _install_declarative(app_engine, _current_workspace(ext_app), _local_spec(url))

    body = (
        await api.post(
            "/api/extensions/knowledge_sources/acme-tickets/probe",
            json={"config": {}},
            headers=CSRF,
        )
    ).json()
    assert body["record_count_on_page"] == 3
    assert body["sample_records"][-1] == "...truncated"
    assert len(json.dumps(body["sample_records"])) < 20_000


async def test_only_the_first_page_is_fetched(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    """A probe is a look, not a sync — `max_pages` is forced to 1 by copying the
    spec, so a source configured for 10 pages makes exactly one request."""
    state, url = vendor
    state["payload"] = {"data": {"items": [{"id": 1}]}}
    spec = _local_spec(url)
    spec["operation"]["pagination"] = {
        "mode": "page",
        "page_param": "page",
        "max_pages": 10,
    }
    await _install_declarative(app_engine, _current_workspace(ext_app), spec)

    await api.post(
        "/api/extensions/knowledge_sources/acme-tickets/probe", json={"config": {}}, headers=CSRF
    )
    assert len(state["requests"]) == 1


async def test_another_workspaces_declarative_extension_is_not_probeable(
    api: httpx.AsyncClient, ext_app: FastAPI, app_engine: AsyncEngine
) -> None:
    """Tenant isolation on the probe path: knowing the exact name buys nothing.
    Runs against `tamtree_app` (NOBYPASSRLS), or it would prove nothing."""
    owner = _current_workspace(ext_app)
    await _install_declarative(app_engine, owner)

    intruder = await _register(ext_app, api, "intruder")
    assert intruder != owner
    resp = await api.post(
        "/api/extensions/knowledge_sources/acme-tickets/probe", json={"config": {}}, headers=CSRF
    )
    assert resp.status_code == 404


# -- H5: dynamic options as a spec ----------------------------------------------


def _spec_with_dropdown(url: str, operation: dict[str, Any] | None = None) -> dict[str, Any]:
    """The source, with a `project` dropdown fed by the vendor's own API."""
    return {
        **SOURCE_SPEC,
        "credentials": [],
        "operation": {"url": url, "response": {"record_path": "data.items"}},
        "params": [
            {
                "name": "project",
                "label": "Project",
                "type": "options",
                "load_options": {
                    "operation": operation or {"url": url, "response": {"record_path": "rows"}},
                    "value_key": "key",
                    "label_key": "title",
                },
            }
        ],
    }


async def test_options_come_from_the_vendors_own_api(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    """U5 closed: before this, no third-party extension in either tier could
    populate a dropdown at all."""
    state, url = vendor
    state["payload"] = {
        "rows": [{"key": "SUP", "title": "Support"}, {"key": "OPS", "title": "Ops"}]
    }
    await _install_declarative(app_engine, _current_workspace(ext_app), _spec_with_dropdown(url))

    resp = await api.post(
        "/api/extensions/knowledge_sources/acme-tickets/options/project",
        json={"values": {}},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["options"] == [
        {"value": "SUP", "label": "Support"},
        {"value": "OPS", "label": "Ops"},
    ]


async def test_an_operation_may_depend_on_an_earlier_answer(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    """ "Pick a project, then list its boards" — the case a static list cannot
    express and the reason `values` is the request body."""
    state, url = vendor
    state["payload"] = {"rows": [{"key": "b1", "title": "Board One"}]}
    spec = _spec_with_dropdown(
        url,
        operation={"url": f"{url}?project={{param.project}}", "response": {"record_path": "rows"}},
    )
    spec["params"].insert(0, {"name": "project", "label": "Project", "type": "string"})
    spec["params"][1]["name"] = "board"
    await _install_declarative(app_engine, _current_workspace(ext_app), spec)

    resp = await api.post(
        "/api/extensions/knowledge_sources/acme-tickets/options/board",
        json={"values": {"project": "SUP"}},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["options"] == [{"value": "b1", "label": "Board One"}]
    assert "project=SUP" in state["requests"][-1]


async def test_records_missing_the_declared_keys_are_counted_not_swallowed(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    """A silently short dropdown is this tier's version of the
    unauthenticated-request problem — it sends the author looking elsewhere."""
    state, url = vendor
    state["payload"] = {"rows": [{"key": "SUP", "title": "Support"}, {"key": "OPS"}, {}]}
    await _install_declarative(app_engine, _current_workspace(ext_app), _spec_with_dropdown(url))

    body = (
        await api.post(
            "/api/extensions/knowledge_sources/acme-tickets/options/project",
            json={"values": {}},
            headers=CSRF,
        )
    ).json()
    assert len(body["options"]) == 1
    assert body["skipped"] == 2


async def test_a_param_without_a_dropdown_spec_is_404(
    api: httpx.AsyncClient, ext_app: FastAPI, app_engine: AsyncEngine
) -> None:
    await _install_declarative(app_engine, _current_workspace(ext_app))
    resp = await api.post(
        "/api/extensions/knowledge_sources/acme-tickets/options/project",
        json={"values": {}},
        headers=CSRF,
    )
    assert resp.status_code == 404, resp.text


async def test_a_failed_options_fetch_is_an_error_not_an_empty_list(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    """An empty dropdown reads as "the vendor has none", which is the wrong
    thing to tell someone whose credential just expired."""
    state, url = vendor
    state["status"] = 500
    await _install_declarative(app_engine, _current_workspace(ext_app), _spec_with_dropdown(url))

    resp = await api.post(
        "/api/extensions/knowledge_sources/acme-tickets/options/project",
        json={"values": {}},
        headers=CSRF,
    )
    assert resp.status_code == 422
    assert "500" in resp.text


async def test_loading_options_is_not_an_egress_bypass(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BC-H, this endpoint. Same shape as the probe: an author-supplied spec run
    on the server at a user's request."""
    monkeypatch.setenv("TAMTREE_EGRESS_BLOCK_PRIVATE", "true")
    spec = _spec_with_dropdown(
        "https://api.acme.example/tickets",
        operation={"url": "http://169.254.169.254/latest/meta-data/"},
    )
    await _install_declarative(app_engine, _current_workspace(ext_app), spec)

    resp = await api.post(
        "/api/extensions/knowledge_sources/acme-tickets/options/project",
        json={"values": {}},
        headers=CSRF,
    )
    assert resp.status_code == 422
    assert "blocked" in resp.text


async def test_another_workspaces_extension_has_no_options(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    _state, url = vendor
    await _install_declarative(app_engine, _current_workspace(ext_app), _spec_with_dropdown(url))
    await _register(ext_app, api, "optintruder")

    resp = await api.post(
        "/api/extensions/knowledge_sources/acme-tickets/options/project",
        json={"values": {}},
        headers=CSRF,
    )
    assert resp.status_code == 404


async def test_a_code_extension_can_carry_a_dropdown_spec_too(
    api: httpx.AsyncClient, registry: PluginRegistry, vendor: tuple[dict[str, Any], str]
) -> None:
    """Tier-blindness (G9's rule): the endpoint reads a manifest, and a code
    extension's manifest may declare `load_options` exactly as a spec does."""
    state, url = vendor
    state["payload"] = {"rows": [{"key": "eu", "title": "Europe"}]}
    registry.register(
        GROUP_VECTOR_STORES,
        "regionvector",
        _RegionStore(url),
        plugin="tamtree-acme",
    )

    resp = await api.post(
        "/api/extensions/vector_stores/regionvector/options/region",
        json={"values": {}},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["options"] == [{"value": "eu", "label": "Europe"}]


# -- declarative nodes on the palette (H6) -------------------------------------

NODE_SPEC: dict[str, Any] = {
    "kind": "custom.acme-tickets",
    "display_name": "Acme Tickets",
    "description": "Tickets from the Acme API.",
    "version": 3,
    "params": [{"name": "project", "label": "Project", "type": "string", "required": True}],
    "credentials": [{"type": "api_key"}],
    "operation": {
        "url": "https://api.acme.example/v2/projects/{param.project}/tickets",
        "auth": {"kind": "bearer", "credential_field": "api_key"},
        "response": {"record_path": "data.items"},
    },
}


async def test_a_declarative_node_is_on_the_palette_with_its_tier_and_version(
    api: httpx.AsyncClient, ext_app: FastAPI, app_engine: AsyncEngine
) -> None:
    """The editor's catalog is what makes the §17.8 matrix row true."""
    await _install_declarative(
        app_engine, _current_workspace(ext_app), NODE_SPEC, family=GROUP_NODES
    )

    resp = await api.get("/api/node-types")
    assert resp.status_code == 200, resp.text
    entry = _by_name(resp.json())["custom.acme-tickets"]
    assert entry["tier"] == "declarative"
    assert entry["version"] == 3
    assert entry["kind"] == "action"
    assert [port["name"] for port in entry["outputs"]] == ["main", "error"]
    # D-G2's payoff: the params arrive in the vocabulary the panel already reads.
    assert [param["name"] for param in entry["params"]] == ["project"]


async def test_an_installed_node_reports_the_code_tier(api: httpx.AsyncClient) -> None:
    """The badge is provenance, so every shipped node states its side of it."""
    resp = await api.get("/api/node-types")
    entry = _by_name(resp.json())["tamtree.wait"]
    assert entry["tier"] == "code"


async def test_another_workspaces_node_is_not_on_the_palette(
    api: httpx.AsyncClient, ext_app: FastAPI, app_engine: AsyncEngine
) -> None:
    await _install_declarative(
        app_engine, _current_workspace(ext_app), NODE_SPEC, family=GROUP_NODES
    )
    await _register(ext_app, api, "paletteintruder")

    resp = await api.get("/api/node-types")
    assert "custom.acme-tickets" not in _by_name(resp.json())


async def test_a_declarative_node_is_probeable_from_the_inspector(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    """H4's probe, pointed at the node family — one implementation, two surfaces."""
    state, url = vendor
    state["payload"] = {"data": {"items": [{"id": "t-1"}]}}
    spec = {
        **NODE_SPEC,
        "credentials": [],
        "operation": {"url": url, "response": {"record_path": "data.items"}},
    }
    await _install_declarative(app_engine, _current_workspace(ext_app), spec, family=GROUP_NODES)

    resp = await api.post(
        "/api/extensions/nodes/custom.acme-tickets/probe",
        json={"config": {"project": "atlas"}},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["sample_records"] == [{"id": "t-1"}]


async def test_probing_a_per_item_node_without_an_item_says_so(
    api: httpx.AsyncClient, ext_app: FastAPI, app_engine: AsyncEngine
) -> None:
    """A per-item node's request is shaped by the item it runs for, so the probe
    explains what to do rather than inheriting a placeholder error."""
    spec = {
        "kind": "custom.acme-enrich",
        "display_name": "Acme Enrich",
        "operation": {"url": "https://api.acme.example/t/{item.id}", "per_item": True},
    }
    await _install_declarative(app_engine, _current_workspace(ext_app), spec, family=GROUP_NODES)

    resp = await api.post(
        "/api/extensions/nodes/custom.acme-enrich/probe",
        json={"config": {}},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert "sample item" in body["detail"]


async def test_probing_a_declarative_trigger_says_it_did_not_fire(
    api: httpx.AsyncClient,
    ext_app: FastAPI,
    app_engine: AsyncEngine,
    vendor: tuple[dict[str, Any], str],
) -> None:
    """H8: a trigger's Test button runs the poll and shows the records. Someone
    clicking it has every reason to wonder whether they just started a run, so
    the answer is in the reply rather than in a doc they must go find."""
    state, url = vendor
    state["payload"] = {"data": {"items": [{"id": "t-1"}]}}
    await _install_declarative(
        app_engine,
        _current_workspace(ext_app),
        {
            "kind": "custom.acme-new-tickets",
            "display_name": "New Acme ticket",
            "version": 1,
            "trigger": {
                "operation": {"url": url, "response": {"record_path": "data.items"}},
                "dedupe_key": "id",
            },
        },
        family=GROUP_NODES,
    )

    response = await api.post(
        "/api/extensions/nodes/custom.acme-new-tickets/probe",
        json={"config": {}},
        headers=CSRF,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert "did not fire the trigger" in body["detail"]
    assert body["sample_records"] == [{"id": "t-1"}]


# -- B5: `GET /api/extensions/scaffolds` ---------------------------------------
#
# The studio's Develop tab is a documentation surface, so its entire value is
# being accurate about `scaffold_extension.py`. Nothing else in this suite fails
# on a plausible-but-wrong family/tier matrix, which is why these assert the
# response against `SUPPORTED_TIERS` and the render functions themselves rather
# than against a fixture someone typed out.


async def test_scaffolds_reports_exactly_the_supported_tiers_matrix(
    api: httpx.AsyncClient,
) -> None:
    """Pair by pair, in both directions.

    Every family the endpoint reports has a matrix row and every matrix row is
    reported — a listing that quietly dropped a family would read as "this family
    cannot be authored", which is a different and false claim.
    """
    response = await api.get("/api/extensions/scaffolds")
    assert response.status_code == 200, response.text
    items = response.json()["items"]

    assert len({item["family"] for item in items}) == len(items)  # no family twice
    assert {item["group"] for item in items} == set(SUPPORTED_TIERS)

    for item in items:
        supported = SUPPORTED_TIERS[item["group"]]
        # Both tiers are always present as rows; `supported` is what differs.
        # Omitting the unsupported one would make "no answer" and "no" the same.
        assert [tier["tier"] for tier in item["tiers"]] == ["code", "declarative"]
        for tier in item["tiers"]:
            assert tier["supported"] is (tier["tier"] in supported), (item["family"], tier)


async def test_scaffolds_offers_a_command_exactly_when_the_cli_would_render_one(
    api: httpx.AsyncClient,
) -> None:
    """`command` and `unavailable` are complements, checked against the renderer.

    A UI must never be able to print a command `tamtree new` refuses, nor
    withhold one it would take — so every advertised pair is rendered for real,
    and every withheld one is asserted to raise.
    """
    items = (await api.get("/api/extensions/scaffolds")).json()["items"]
    assert items

    for item in items:
        for tier in item["tiers"]:
            render = (
                render_plugin_scaffold
                if tier["tier"] == "code"
                else render_declarative_extension_scaffold
            )
            if tier["command"] is None:
                assert tier["unavailable"], (item["family"], tier)
                with pytest.raises(ScaffoldError):
                    render("acme", family=item["family"])
            else:
                assert tier["unavailable"] is None, (item["family"], tier)
                assert render("acme", family=item["family"]), (item["family"], tier)


async def test_scaffolds_keeps_a_supported_tier_that_has_no_template_yet(
    api: httpx.AsyncClient,
) -> None:
    """The one row a hand-written matrix would get wrong.

    `nodes` carries the declarative tier in full since H6, but no §17.10 resource
    schema ships for it, so `tamtree new extension --declarative --family nodes`
    is refused. Both halves are true at once and the response says both: the tier
    is `supported`, and it still has no `command`. Collapsing them either way —
    dropping the tier, or advertising a command that fails — is the failure this
    endpoint exists to prevent.
    """
    items = (await api.get("/api/extensions/scaffolds")).json()["items"]
    nodes = next(item for item in items if item["family"] == "nodes")
    declarative = next(tier for tier in nodes["tiers"] if tier["tier"] == "declarative")

    assert declarative["supported"] is True
    assert declarative["command"] is None
    assert "no resource schema" in declarative["unavailable"]

    code = next(tier for tier in nodes["tiers"] if tier["tier"] == "code")
    assert code["command"] == "tamtree new plugin <name> --family nodes"


# --- §17.2 brand icons -------------------------------------------------------


ICON_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
    b'<path d="M4 4h16v16H4z" fill="#0A66C2"/></svg>'
)


@pytest.fixture
def iconed(registry: PluginRegistry) -> str:
    """A registered extension carrying a validated icon.

    Seeded the way a plugin load leaves the registry — `_load_icon` has already
    read and validated the bytes by the time any request arrives, which is
    exactly what lets the route serve without touching disk. The resolution half
    is pinned in the SDK's own `test_registry_icons.py`; what is under test here
    is the HTTP behaviour on top of it.
    """
    registry._icons[(GROUP_VECTOR_STORES, "acmevector")] = validate_icon(ICON_SVG)
    return "acmevector"


async def test_a_bundled_icon_is_served_as_svg(api: httpx.AsyncClient, iconed: str) -> None:
    response = await api.get(f"/api/extensions/vector_stores/{iconed}/icon")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert response.content == ICON_SVG
    assert response.headers["etag"]


async def test_an_unchanged_icon_answers_304(api: httpx.AsyncClient, iconed: str) -> None:
    """Content-addressed: a reinstall changes the ETag, nothing else has to."""
    first = await api.get(f"/api/extensions/vector_stores/{iconed}/icon")
    again = await api.get(
        f"/api/extensions/vector_stores/{iconed}/icon",
        headers={"If-None-Match": first.headers["etag"]},
    )

    assert again.status_code == 304
    assert again.content == b""


async def test_an_extension_without_an_icon_is_a_404(api: httpx.AsyncClient) -> None:
    """The ordinary case, not an error — the palette reads it as 'fall through'."""
    response = await api.get("/api/extensions/vector_stores/legacyvector/icon")
    assert response.status_code == 404


async def test_an_icon_for_an_unknown_family_is_a_404(api: httpx.AsyncClient) -> None:
    response = await api.get("/api/extensions/nonsense/acmevector/icon")
    assert response.status_code == 404
