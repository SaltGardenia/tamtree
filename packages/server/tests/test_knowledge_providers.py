"""Core's `http` and `mcp` knowledge providers.

The `http` provider is held to the same `KnowledgeProviderContract` every
provider plugin is, run in-process against `examples/knowledge-http-mock` — the
reference service, so the provider and the contract it speaks are checked
together. No network: the mock is mounted on an ASGI transport.
"""

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_PROVIDERS
from tamtree_plugin_sdk.knowledge_provider import (
    Ingestable,
    IngestDocument,
    KnowledgeProvider,
    KnowledgeProviderError,
    RetrievalRequest,
    StoreUnavailableError,
)
from tamtree_plugin_sdk.standard_webhooks import generate_secret
from tamtree_plugin_sdk.testing import KnowledgeProviderContract, RecordingRegistrar
from tamtree_server.knowledge.http_provider import HttpKnowledgeProvider
from tamtree_server.knowledge.mcp_provider import McpKnowledgeProvider, chunks_from_tool_result
from tamtree_server.knowledge.providers import register, resolve_provider

_MOCK = Path(__file__).resolve().parents[3] / "examples" / "knowledge-http-mock" / "app.py"


def _mock_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("knowledge_http_mock", _MOCK)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _bound(
    app: Any, *, credential: dict[str, str] | None = None, ingest: bool = True
) -> KnowledgeProvider:
    def client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app))

    return HttpKnowledgeProvider(http=client).for_config(
        config={"capabilities": {"filters": True, "ingest": ingest}},
        credential={"url": "http://kb-mock", **(credential or {})},
    )


class TestHttpProviderOverTheMock(KnowledgeProviderContract):
    """The full provider contract, against the reference service."""

    @pytest.fixture(autouse=True)
    def _app(self, tmp_path: Path) -> None:
        self.app = _mock_module().create_app(tmp_path / "data.json")

    def make_provider(self) -> KnowledgeProvider:
        return _bound(self.app)


async def test_bearer_token_and_signature_reach_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = generate_secret()
    monkeypatch.setenv("KNOWLEDGE_MOCK_TOKEN", "t0ken")
    monkeypatch.setenv("KNOWLEDGE_MOCK_SIGNING_SECRET", secret)
    app = _mock_module().create_app(tmp_path / "data.json")

    good = _bound(app, credential={"token": "t0ken", "signing_secret": secret})
    request = RetrievalRequest(workspace_id="ws", kb_id="kb", query="anything", k=3)
    assert (await good.search(request)).chunks == []

    with pytest.raises(KnowledgeProviderError, match="401"):
        await _bound(app, credential={"token": "wrong", "signing_secret": secret}).search(request)
    with pytest.raises(KnowledgeProviderError, match="401"):
        await _bound(app, credential={"token": "t0ken"}).search(request)


async def test_an_unreachable_service_is_store_unavailable_not_empty() -> None:
    """decision 7: no local copy to fall back to, so this is an error
    an agent can relay — never "nothing matched"."""

    def refused() -> httpx.AsyncClient:
        def fail(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        return httpx.AsyncClient(transport=httpx.MockTransport(fail))

    provider = HttpKnowledgeProvider(http=refused).for_config(
        config={}, credential={"url": "https://kb.example.com"}
    )
    with pytest.raises(StoreUnavailableError, match=r"kb\.example\.com") as raised:
        await provider.search(RetrievalRequest(workspace_id="ws", kb_id="kb", query="q"))
    assert raised.value.retryable


async def test_a_server_error_is_store_unavailable() -> None:
    def broken() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(503)))

    provider = HttpKnowledgeProvider(http=broken).for_config(
        config={}, credential={"url": "https://kb.example.com"}
    )
    with pytest.raises(StoreUnavailableError, match="503"):
        await provider.search(RetrievalRequest(workspace_id="ws", kb_id="kb", query="q"))


def test_declared_ingest_picks_the_ingesting_variant(tmp_path: Path) -> None:
    app = _mock_module().create_app(tmp_path / "data.json")
    assert isinstance(_bound(app, ingest=True), Ingestable)
    assert not isinstance(_bound(app, ingest=False), Ingestable)


def test_the_studio_switches_set_the_capabilities() -> None:
    """The Studio stores the manifest's switches as flat keys next to
    `credential_id`; they must reach the bound provider."""
    provider = HttpKnowledgeProvider().for_config(
        config={"credential_id": "c1", "filters": False, "ingest": True, "acl": True},
        credential={"url": "https://kb.example.com"},
    )
    assert isinstance(provider, Ingestable)
    assert (provider.capabilities.filters, provider.capabilities.acl) == (False, True)


def test_an_untouched_switch_means_its_default() -> None:
    """The Studio shows a switch's default but saves only the switches the user
    changed; an untouched "filters" switch shows on, so it must be on."""
    provider = HttpKnowledgeProvider().for_config(
        config={"credential_id": "c1"}, credential={"url": "https://kb.example.com"}
    )
    assert provider.capabilities.filters
    assert not isinstance(provider, Ingestable)


def test_a_switch_overrides_the_capabilities_object() -> None:
    provider = HttpKnowledgeProvider().for_config(
        config={"capabilities": {"filters": True, "ingest": True}, "ingest": False},
        credential={"url": "https://kb.example.com"},
    )
    assert not isinstance(provider, Ingestable)
    assert provider.capabilities.filters


def test_the_manifest_asks_for_the_credential_and_the_switches() -> None:
    """Without a manifest the Studio synthesizes a bare one, with no credential
    field, and a knowledge base on `http` cannot be finished there."""
    manifest = HttpKnowledgeProvider.manifest
    assert manifest.name == HttpKnowledgeProvider.name
    assert [c.type for c in manifest.credentials] == ["knowledge_http"]
    assert {(f.name, f.type) for f in manifest.params} == {
        ("filters", "boolean"),
        ("ingest", "boolean"),
        ("acl", "boolean"),
    }


def test_a_credential_without_a_url_is_refused() -> None:
    with pytest.raises(KnowledgeProviderError, match="URL"):
        HttpKnowledgeProvider().for_config(config={}, credential={"token": "x"})


async def test_citations_survive_the_wire(tmp_path: Path) -> None:
    app = _mock_module().create_app(tmp_path / "data.json")
    provider = _bound(app)
    assert isinstance(provider, Ingestable)
    await provider.ingest(
        "ws",
        "kb",
        [
            IngestDocument(
                document_id="d1", title="Tea", uri="s3://b/tea.md", content=b"green tea guide"
            )
        ],
    )
    payload = await provider.search(RetrievalRequest(workspace_id="ws", kb_id="kb", query="tea"))
    (chunk,) = payload.chunks
    assert chunk.citation is not None
    assert (chunk.citation.uri, chunk.citation.title) == ("s3://b/tea.md", "Tea")


# -- mcp -------------------------------------------------------------------------


class _Block:
    def __init__(self, text: str) -> None:
        self.text = text


def test_mcp_reads_structured_content_first() -> None:
    chunks = chunks_from_tool_result(
        [_Block("ignored")],
        {"chunks": [{"id": "a", "text": "alpha", "uri": "https://x/a", "score": 0.9}]},
    )
    assert [(c.id, c.text, c.score) for c in chunks] == [("a", "alpha", 0.9)]
    assert chunks[0].citation is not None and chunks[0].citation.uri == "https://x/a"


def test_mcp_reads_json_text_then_plain_text() -> None:
    blocks = [_Block(json.dumps([{"text": "one"}, {"text": "two"}])), _Block("free text")]
    chunks = chunks_from_tool_result(blocks, None)
    assert [c.text for c in chunks] == ["one", "two", "free text"]
    # No id from the server: a stable one, so replays record the same chunk_ids.
    again = chunks_from_tool_result(blocks, None)
    assert [c.id for c in chunks] == [c.id for c in again]


def test_mcp_needs_a_url_and_a_tool() -> None:
    with pytest.raises(KnowledgeProviderError, match="url"):
        McpKnowledgeProvider().for_config(config={"tool": "search"}, credential={})


# -- wiring ----------------------------------------------------------------------


class _Host:
    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []

    async def credential(self, workspace_id: str, credential_id: str) -> dict[str, str]:
        self.asked.append((workspace_id, credential_id))
        return {"url": "https://kb.example.com", "token": "secret"}

    def http(self) -> Any:
        raise AssertionError("not called while resolving")


def test_core_registers_http_and_mcp() -> None:
    registrar = RecordingRegistrar()
    register(registrar)
    assert registrar.names(GROUP_KNOWLEDGE_PROVIDERS) == ["http", "mcp"]
    # And both satisfy the family Protocol the real registry checks.
    registry = PluginRegistry()
    for name in ("http", "mcp"):
        provider = registrar.get(GROUP_KNOWLEDGE_PROVIDERS, name)
        registry.register(GROUP_KNOWLEDGE_PROVIDERS, name, provider, plugin="core")


async def test_resolve_decrypts_the_kb_credential_and_never_passes_its_id_on() -> None:
    host = _Host()
    registry = PluginRegistry(host=host)  # type: ignore[arg-type]
    seen: dict[str, Any] = {}

    class _Recording(HttpKnowledgeProvider):
        def for_config(
            self, *, config: dict[str, Any], credential: dict[str, str]
        ) -> KnowledgeProvider:
            seen.update(config=config, credential=credential)
            return super().for_config(config=config, credential=credential)

    registry.register(GROUP_KNOWLEDGE_PROVIDERS, "http", _Recording(), plugin="core")
    await resolve_provider(registry, "ws_a", "http", {"credential_id": "cred_1", "x": 1})
    assert host.asked == [("ws_a", "cred_1")]
    assert seen["config"] == {"x": 1}
    assert seen["credential"]["token"] == "secret"
