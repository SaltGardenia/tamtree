"""The shipped declarative reference actually works.

`examples/packages/support-triage-suite/template/knowledge-sources/acme-tickets.yaml`
is the declarative tier's worked example: the file a third party reads and copies.
A reference nobody executes rots exactly the way the plugin guide's one worked
example already did, so these tests read the **shipped file** — never a copy — and
run it through the real runtime against the package's **own fixture API**.

Two things are proven together, which is the point:

- the spec is valid, complete, and demonstrates every feature it claims to;
- the spec and the fixture agree. A reference whose endpoint drifted from its
  example would be worse than none, and nothing else in the repo would notice.

The live half's acceptance — package → install into a *second* workspace →
ingest with no restart — is the journey's, because it needs a running instance.
See `examples/packages/support-triage-suite/journey.sh`.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from tamtree_kernel.knowledge_source_spec import KnowledgeSourceSpec
from tamtree_plugin_sdk.http_client import SafeHttpClient
from tamtree_plugin_sdk.testing import FakeIngestContext
from tamtree_server.declarative_extensions import DeclarativeKnowledgeSource

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGE = REPO_ROOT / "examples" / "packages" / "support-triage-suite"
RESOURCE = PACKAGE / "template" / "knowledge-sources" / "acme-tickets.yaml"
FIXTURE = PACKAGE / "fixture-api" / "tickets_api.py"


def _load_fixture() -> Any:
    """Import the shipped fixture API by path — it is a script, not a package."""
    spec = importlib.util.spec_from_file_location("_tickets_fixture", FIXTURE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _document() -> dict[str, Any]:
    return dict(yaml.safe_load(RESOURCE.read_text()))


def _spec() -> KnowledgeSourceSpec:
    return KnowledgeSourceSpec.model_validate(_document()["spec"])


class _FixtureHttp:
    """Replays the shipped fixture's own pages, and records what was sent.

    Deliberately not a hand-written response set: calling `tickets_api.page` is
    what makes "the spec and the fixture agree" a real assertion rather than two
    independent fictions that happen to match today. It also mirrors the
    fixture's 401, so a spec that declared `auth` and failed to send it fails
    here instead of silently indexing error pages.
    """

    def __init__(self) -> None:
        self.fixture = _load_fixture()
        self.requests: list[tuple[str, dict[str, Any]]] = []

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self.requests.append((url, kwargs))
        if not str(kwargs.get("headers", {}).get("Authorization", "")).startswith("Bearer "):
            return httpx.Response(401, json={"error": "missing bearer token"})
        cursor = (kwargs.get("params") or {}).get("cursor")
        return httpx.Response(200, json=self.fixture.page(cursor))


@pytest.fixture
def http(monkeypatch: pytest.MonkeyPatch) -> _FixtureHttp:
    """Patch `SafeHttpClient.request`, because the declarative source builds its
    own client rather than taking one from the context — the egress policy is the
    source's, not the caller's."""
    stub = _FixtureHttp()

    async def _request(self: Any, method: str, url: str, **kwargs: Any) -> httpx.Response:
        return await stub.request(method, url, **kwargs)

    monkeypatch.setattr(SafeHttpClient, "request", _request)
    return stub


# -- the spec is valid and complete --------------------------------------------


def test_the_resource_is_a_valid_knowledge_source() -> None:
    document = _document()
    assert document["apiVersion"] == "tamtree.dev/v1"
    assert document["kind"] == "KnowledgeSource"
    assert _spec().kind == "acme-tickets"


def test_it_demonstrates_every_feature_the_tier_offers() -> None:
    """The spec'd surface for this reference: templated params, credential-slot
    auth, cursor pagination, `record_path`, and record mapping. Omitting one
    would send its reader to the source code, which is the failure this file
    exists to prevent."""
    spec = _spec()
    assert {param.name for param in spec.params} == {"api_host", "project"}
    assert "{param.api_host}" in spec.operation.url
    assert "{param.project}" in spec.operation.url
    assert spec.credentials and spec.credentials[0].type == "api_key"
    assert spec.operation.auth is not None and spec.operation.auth.kind == "bearer"
    assert spec.operation.pagination.mode == "cursor"
    assert spec.operation.pagination.cursor_path == "meta.next_cursor"
    assert spec.operation.response.record_path == "data.items"
    assert spec.records.embed_keys == ["subject", "body"]
    assert spec.records.metadata_keys == ["status", "priority"]
    assert spec.records.uri_key == "html_url"


def test_it_carries_no_secret_of_its_own() -> None:
    """A literal token in `headers` is precisely what the package secret
    scan catches. The reference must model declaring a credential, not embedding
    one."""
    headers = _spec().operation.headers
    assert "authorization" not in {key.lower() for key in headers}
    assert not any("token" in value.lower() or "key" in value.lower() for value in headers.values())


def test_it_materializes_a_manifest_the_studio_can_render() -> None:
    """The payoff: the add-source form is generated from this, with no
    source-specific frontend code anywhere."""
    manifest = _spec().extension_manifest()
    assert manifest.name == "acme-tickets"
    assert manifest.display_name == "Acme Tickets"
    # Forced, not read: a resource is data installed at runtime and cannot claim
    # to be a code extension whatever it says.
    assert manifest.tier == "declarative"
    assert [param.name for param in manifest.params] == ["api_host", "project"]


# -- the spec and the fixture agree --------------------------------------------


async def test_it_fetches_every_page_into_one_document(http: _FixtureHttp) -> None:
    """Every page is read, and the whole source is one document."""
    source = DeclarativeKnowledgeSource(_spec())
    ctx = _context()

    iterator = await source.fetch(
        {"api_host": "127.0.0.1", "project": "SUP", "credential_id": "cred-1"}, ctx
    )
    documents = [document async for document in iterator]

    fixture_total = len(http.fixture._TICKETS)
    assert len(documents) == 1, "one document per API source, however many records"
    assert documents[0].metadata["record_count"] == fixture_total, "pagination stopped early"
    # Three requests for five tickets at PAGE_SIZE 2 — a single-page fixture
    # would pass with the cursor wiring entirely broken.
    assert len(http.requests) == 3


async def test_the_document_carries_every_record_and_the_declared_mapping(
    http: _FixtureHttp,
) -> None:
    source = DeclarativeKnowledgeSource(_spec())
    ctx = _context()

    iterator = await source.fetch(
        {"api_host": "127.0.0.1", "project": "SUP", "credential_id": "cred-1"}, ctx
    )
    document = await anext(aiter(iterator))
    ticket = http.fixture._TICKETS[0]

    # A declarative source fetches as it yields, so `fetch` always produces the
    # *fetched* shape — the discovered one belongs to `emit_child` alone.
    assert document.content_ref is not None
    records = [json.loads(line) for line in ctx.objects[document.content_ref].decode().splitlines()]
    assert len(records) == len(http.fixture._TICKETS)
    assert records[0]["subject"] == ticket["subject"]
    assert records[0]["html_url"] == ticket["html_url"]

    # The declared block, as the field map the ingest actually chunks with —
    # `embed_keys` become the indexed text, everything else stays filterable.
    field_map = source.field_map
    assert field_map.embed == ("subject", "body")
    assert set(field_map.metadata) == {"status", "priority", "id", "html_url"}


async def test_the_declared_credential_is_actually_sent(http: _FixtureHttp) -> None:
    """The fixture 401s without a bearer token, so a spec that declared `auth`
    but failed to send it would fail here rather than silently indexing errors."""
    source = DeclarativeKnowledgeSource(_spec())
    ctx = _context()

    iterator = await source.fetch(
        {"api_host": "127.0.0.1", "project": "SUP", "credential_id": "cred-1"}, ctx
    )
    [document async for document in iterator]
    _url, kwargs = http.requests[0]
    assert kwargs["headers"]["Authorization"] == "Bearer fixture-token"


async def test_the_rendered_url_matches_the_fixtures_route(http: _FixtureHttp) -> None:
    """The two halves of the reference agreeing, asserted directly: the fixture
    404s on any path without `/tickets`, and the port is the one it binds."""
    source = DeclarativeKnowledgeSource(_spec())
    ctx = _context()

    iterator = await source.fetch(
        {"api_host": "127.0.0.1", "project": "SUP", "credential_id": "cred-1"}, ctx
    )
    [document async for document in iterator]
    url = http.requests[0][0]
    assert url == "http://127.0.0.1:8099/v1/projects/SUP/tickets"


def test_the_fixture_paginates_to_exhaustion() -> None:
    """Guards the fixture itself: a `next_cursor` that never goes `None` would
    make the tests above pass by looping to `max_pages` instead of finishing."""
    fixture = _load_fixture()
    seen: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(10):
        payload = fixture.page(cursor)
        seen.extend(payload["data"]["items"])
        cursor = payload["meta"]["next_cursor"]
        if cursor is None:
            break
    assert cursor is None
    assert len(seen) == len(fixture._TICKETS)


# -- it is part of the package, not beside it ----------------------------------


def test_the_template_manifest_ships_the_resource() -> None:
    """A resource the manifest does not list is not installed — it would be a
    file in the repo that never reaches a workspace."""
    manifest = yaml.safe_load((PACKAGE / "template" / "template.yaml").read_text())
    assert "knowledge-sources/acme-tickets.yaml" in manifest["spec"]["resources"]


def test_the_packages_own_endpoint_passes_the_slot_lint() -> None:
    """The ban on raw endpoints applies to a resource *referencing* a
    dependency by slot, not to a source declaring its own. Getting this backwards
    would make every declarative source unpackageable."""
    from tamtree_kernel import (
        ResourceEnvelope,
        ResourceMeta,
        TemplateManifest,
        TemplateMeta,
        TemplateSpec,
    )
    from tamtree_server.templates.package_io import TemplatePackage, lint_external_slot_refs

    package = TemplatePackage(
        manifest=TemplateManifest(
            metadata=TemplateMeta(name="support-triage-suite"), spec=TemplateSpec()
        ),
        resources=[
            (
                "knowledge-sources/acme-tickets.yaml",
                ResourceEnvelope(
                    kind="KnowledgeSource",
                    metadata=ResourceMeta(name="acme-tickets"),
                    spec=_document()["spec"],
                ),
            )
        ],
    )
    lint_external_slot_refs(package)


def _context() -> FakeIngestContext:
    """A v2 context holding the credential the resource's `auth` block expects to
    be bound to at install (made reachable from a spec)."""
    return FakeIngestContext(credentials={"cred-1": {"api_key": "fixture-token"}})


@pytest.fixture(autouse=True)
def _drop_fixture_module() -> Any:
    yield
    sys.modules.pop("_tickets_fixture", None)


def test_the_frontend_fixture_matches_the_shipped_resource() -> None:
    """The drift guard between the two halves's payoff.

    `ExtensionConfigForm.test.tsx` renders the add-source form for this exact
    source to show that no source-specific frontend code exists. It cannot read
    the YAML — the frontend has no YAML parser and adding one for a single test
    is not worth a lockfile change — so it renders a committed JSON fixture, and
    this asserts that fixture is what `/api/extensions` would actually return.
    Regenerate the fixture, do not edit it, if this fails.
    """
    import json

    fixture = json.loads(
        (
            REPO_ROOT / "packages/frontend/src/components/__fixtures__/acme-tickets.extension.json"
        ).read_text()
    )
    manifest = _spec().extension_manifest()
    assert fixture["name"] == _spec().kind
    assert fixture["family"] == "knowledge_sources"
    assert fixture["tier"] == "declarative"
    assert fixture["manifest"] == json.loads(manifest.model_dump_json())
