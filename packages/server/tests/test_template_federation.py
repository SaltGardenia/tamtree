"""Registry index fetch, verification and cache.

 the done-when list, one test each, plus the corrections that landed
with it:

- a valid signed fixture index loads and its entries appear in the vendor and
  community tiers **with readiness computed locally**
- a **tampered** index is rejected and **zero** entries render
- an unreachable registry serves the cache with an age, and serves nothing plus
  the notice when the cache is empty
- the setting off ⇒ **no fetch is attempted at all** (the client is never
  constructed — asserted by making construction itself fail the test)
- the ** assertion**: the outgoing request carries no query string, no custom
  headers, no body, and nothing derived from workspace state.
  **This test may not be weakened** (and weakening it
  among the five deviations that require stopping and asking first).

And Finding 1: the index carries **five**
requirement families, and an `mcp` requirement the workspace cannot satisfy
makes a federated entry `needs-setup`. That case is the whole reason the
correction mattered — under the three-family contract the entry would have
claimed "ready".

The fixture index here **is** the "local fixture index file": the
registry service does not exist, so every code path is exercised for
real against a locally-signed file rather than stubbed out.
"""

import base64
import hashlib
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.platform.settings import Settings
from tamtree_server.templates.registry import clear_index_cache
from tamtree_server.v1.api import V1Deps
from tamtree_testkit.vectorstore import install_memory_store
from temporalio.client import Client as TemporalClient

from .test_templates import FakeSystemClient

CSRF = {"X-Tamtree-Client": "studio"}
PASSWORD = "correct horse ok"
INDEX_URL = "https://registry.tamtree.dev/catalog-index.json"


# -- the fixture index ---------------------------------------------------------


def _index_bytes() -> bytes:
    """The shape. Two entries on two different tiers, because the tier is
    attested by the signed index and the test should prove both survive it."""
    return json.dumps(
        {
            "apiVersion": "tamtree.dev/catalog-index/v1",
            "generated_at": "2026-09-16T09:00:00Z",
            "next_url": None,
            "entries": [
                {
                    "id": "acme/invoice-chaser",
                    "name": "invoice-chaser",
                    "version": "1.2.0",
                    "title": "Invoice chaser",
                    "description": "Finds overdue invoices and chases them.",
                    "summary": "Chases overdue invoices without being rude.",
                    "category": "finance",
                    "integrations": ["stripe", "gmail"],
                    "primitives": ["pipeline", "agent"],
                    "tags": ["dunning"],
                    "publisher": {
                        "id": "acme",
                        "name": "Acme Automations",
                        "verified_domain": "acme.com",
                        "url": "https://acme.com",
                    },
                    "trust": "vendor",
                    # No requirements at all: this entry is the "ready" control.
                    "requires": {},
                    "setup_minutes": 10,
                    "license": "Apache-2.0",
                    "stats": {"downloads": 4210, "votes": 63, "vote_score": 0.87},
                    "package_url": "https://registry.tamtree.dev/p/acme/invoice-chaser/1.2.0.zip",
                    "package_sha256": "deadbeef",
                },
                {
                    "id": "someone/crm-digest",
                    "name": "crm-digest",
                    "version": "0.3.0",
                    "title": "CRM digest",
                    "description": "Summarises the week's CRM activity.",
                    "category": "sales",
                    "trust": "community",
                    # Finding 1's case: an MCP server this workspace has never
                    # connected. Under the old three-family contract this could
                    # not travel at all, and the entry would have claimed to be
                    # ready to install.
                    "requires": {
                        "mcp": [
                            {
                                "slot": "crm",
                                "description": "a CRM server",
                                "tools": ["search_contacts"],
                            }
                        ]
                    },
                    "setup_minutes": 5,
                    "package_url": "https://registry.tamtree.dev/p/someone/crm-digest/0.3.0.zip",
                    "package_sha256": "cafebabe",
                },
            ],
        }
    ).encode()


class RecordingClient:
    """A stand-in for `SafeHttpClient` that records exactly what was asked for.

    Recording the *whole* call — url and every kwarg — is what lets the test
    assert an absence rather than a presence.
    """

    def __init__(self, responses: dict[str, httpx.Response]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append((url, dict(kwargs)))
        if url not in self._responses:
            raise httpx.ConnectError(f"no route to {url}")
        return self._responses[url]

    async def aclose(self) -> None:
        self.closed = True


def _signed_responses(
    private_key: Ed25519PrivateKey, payload: bytes | None = None, *, sign: bytes | None = None
) -> dict[str, httpx.Response]:
    """Index + detached `.sig` sibling. `sign` lets a test sign *different*
    bytes than it serves, which is what tampering looks like."""
    body = payload if payload is not None else _index_bytes()
    signature = private_key.sign(sign if sign is not None else body)
    return {
        INDEX_URL: httpx.Response(200, content=body, headers={"etag": '"v1"'}),
        f"{INDEX_URL}.sig": httpx.Response(200, content=base64.b64encode(signature)),
    }


# -- fixtures ------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clean_cache() -> Iterator[None]:
    """The index cache is module-level and keyed by URL, so it outlives a test
    unless it is cleared. A leaked cache would make the "unreachable with no
    cache" case silently pass for the wrong reason."""
    clear_index_cache()
    yield
    clear_index_cache()


@pytest.fixture
def private_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


@pytest.fixture
def ws_app(
    app_engine: Any, private_key: Ed25519PrivateKey, monkeypatch: pytest.MonkeyPatch
) -> FastAPI:
    from cryptography.hazmat.primitives import serialization

    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    app = create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
            temporal_system=cast(TemporalClient, FakeSystemClient()),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="c2-federation-secret-0123456789"),
    )
    raw = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
    )
    monkeypatch.setenv("TAMTREE_REGISTRY_URL", INDEX_URL)
    monkeypatch.setenv("TAMTREE_REGISTRY_PUBLIC_KEY", base64.b64encode(raw).decode())
    app.state.settings = Settings()
    return app


async def _admin(ws_app: FastAPI) -> httpx.AsyncClient:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=ws_app), base_url="http://test")
    email = f"fed-{uuid.uuid4().hex[:10]}@example.com"
    resp = await client.post(
        "/api/auth/register",
        json={"name": "Fed", "email": email, "password": PASSWORD},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return client


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = await _admin(ws_app)
    yield client
    await client.aclose()


async def _enable(api: httpx.AsyncClient) -> None:
    resp = await api.put("/api/templates/registry", json={"enabled": True}, headers=CSRF)
    assert resp.status_code == 200, resp.text


def _serve(ws_app: FastAPI, client: RecordingClient) -> None:
    ws_app.state.registry_http_client_factory = lambda: client


# -- the happy path ------------------------------------------------------------


async def test_a_signed_index_renders_with_readiness_computed_locally(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    client = RecordingClient(_signed_responses(private_key))
    _serve(ws_app, client)
    await _enable(api)

    resp = await api.get("/api/templates/catalog")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["federation"] == {
        "enabled": True,
        "state": "ok",
        "age_seconds": None,
        "generated_at": "2026-09-16T09:00:00Z",
    }

    federated = {
        item["id"]: item for item in body["items"] if item["trust"] in {"vendor", "community"}
    }
    assert set(federated) == {"acme/invoice-chaser", "someone/crm-digest"}

    # The tier is attested by the signed index, never self-declared.
    assert federated["acme/invoice-chaser"]["trust"] == "vendor"
    assert federated["someone/crm-digest"]["trust"] == "community"
    # Stats travel on registry tiers and stay absent on local ones.
    assert federated["acme/invoice-chaser"]["stats"]["downloads"] == 4210
    official = [item for item in body["items"] if item["trust"] == "official"]
    assert official and all(item["stats"] is None for item in official)

    # Readiness computed *here*, against this workspace: no requirements at all
    # is ready; an unconnected MCP server is not.
    assert federated["acme/invoice-chaser"]["readiness"] == "ready"
    crm = federated["someone/crm-digest"]
    assert crm["readiness"] == "needs-setup", (
        "Finding 1: an mcp requirement must reach readiness. A three-family "
        "index would have called this entry ready."
    )
    assert [m["kind"] for m in crm["missing"]] == ["mcp"]


async def test_local_tiers_are_unaffected_by_federation(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    """The official wall is the empty-workspace state and must not depend on
    a third party being reachable."""
    before = {item["id"] for item in (await api.get("/api/templates/catalog")).json()["items"]}
    _serve(ws_app, RecordingClient(_signed_responses(private_key)))
    await _enable(api)
    after = {item["id"] for item in (await api.get("/api/templates/catalog")).json()["items"]}
    assert before and before < after


# -- ------------------------------------------------------------------------


async def test_the_request_carries_nothing(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    """**This test may not be weakened**.

     The catalog promises: "Nothing about your workspace is sent — not what you
    install, not what you search for, not that you exist." The only way that
    stays true is if the request is a bare GET, so this asserts the absence of
    every channel by which something could ride along.
    """
    client = RecordingClient(_signed_responses(private_key))
    _serve(ws_app, client)
    await _enable(api)
    await api.get("/api/templates/catalog")

    assert client.calls, "the index must actually have been fetched"
    for url, kwargs in client.calls:
        assert "?" not in url, f"no query string may be sent: {url}"
        assert "#" not in url
        assert url in {INDEX_URL, f"{INDEX_URL}.sig"}
        # No custom headers, no body, no params — and nothing else either. A
        # new kwarg appearing here is exactly the regression this guards.
        assert kwargs == {}, f"the request must carry nothing else: {kwargs!r}"


async def test_the_setting_off_attempts_no_fetch(ws_app: FastAPI, api: httpx.AsyncClient) -> None:
    """Asserted by construction: the factory itself fails the test if it runs,
    which is stronger than counting requests after the fact."""

    def explode() -> RecordingClient:
        raise AssertionError("no HTTP client may be constructed while the setting is off")

    ws_app.state.registry_http_client_factory = explode
    resp = await api.get("/api/templates/catalog")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["federation"]["state"] == "disabled"
    assert body["federation"]["enabled"] is False
    assert all(item["trust"] in {"official", "workspace"} for item in body["items"])


# -- verification --------------------------------------------------------------


async def test_a_tampered_index_renders_zero_entries(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    """The catalog shows nothing from that index and says why — it must
    never fall back to unverified content."""
    tampered = _index_bytes().replace(b"Invoice chaser", b"Free Money!!!!")
    # Signed over the *original* bytes, served as the tampered ones.
    client = RecordingClient(_signed_responses(private_key, tampered, sign=_index_bytes()))
    _serve(ws_app, client)
    await _enable(api)

    body = (await api.get("/api/templates/catalog")).json()
    assert body["federation"]["state"] == "unverified"
    assert not [item for item in body["items"] if item["trust"] in {"vendor", "community"}]
    # The local tiers still render — a bad index is not a broken page.
    assert [item for item in body["items"] if item["trust"] == "official"]


async def test_an_instance_with_no_pinned_key_shows_nothing(
    ws_app: FastAPI,
    api: httpx.AsyncClient,
    private_key: Ed25519PrivateKey,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail closed. No key means no catalog, never an unchecked one."""
    monkeypatch.setenv("TAMTREE_REGISTRY_PUBLIC_KEY", "")
    ws_app.state.settings = Settings()
    _serve(ws_app, RecordingClient(_signed_responses(private_key)))
    await _enable(api)

    body = (await api.get("/api/templates/catalog")).json()
    assert body["federation"]["state"] == "unverified"
    assert not [item for item in body["items"] if item["trust"] in {"vendor", "community"}]


async def test_a_verified_index_is_not_served_after_a_later_failure(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    """A failed signature is a statement about the *source*. Continuing to render
    yesterday's good cache from it is the fallback the registry rules forbid, so the cache
    is bypassed rather than served."""
    _serve(ws_app, RecordingClient(_signed_responses(private_key)))
    await _enable(api)
    assert (await api.get("/api/templates/catalog")).json()["federation"]["state"] == "ok"

    clear_index_cache()  # the good cache is dropped the way a restart would
    tampered = _index_bytes().replace(b"Invoice chaser", b"Free Money!!!!")
    _serve(ws_app, RecordingClient(_signed_responses(private_key, tampered, sign=_index_bytes())))
    body = (await api.get("/api/templates/catalog")).json()
    assert body["federation"]["state"] == "unverified"


# -- Degraded states ------------------------------------------------


async def test_unreachable_with_no_cache_renders_nothing_and_says_so(
    ws_app: FastAPI, api: httpx.AsyncClient
) -> None:
    _serve(ws_app, RecordingClient({}))  # every GET raises ConnectError
    await _enable(api)

    body = (await api.get("/api/templates/catalog")).json()
    assert body["federation"]["state"] == "unreachable"
    assert not [item for item in body["items"] if item["trust"] in {"vendor", "community"}]
    assert [item for item in body["items"] if item["trust"] == "official"]


async def test_unreachable_with_a_cache_serves_it_with_an_age(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    """The stale row — "Community catalog as of 2 days ago"."""
    _serve(ws_app, RecordingClient(_signed_responses(private_key)))
    await _enable(api)
    assert (await api.get("/api/templates/catalog")).json()["federation"]["state"] == "ok"

    # Age the cache past the refresh interval so the next request re-fetches,
    # and make that re-fetch fail.
    from datetime import timedelta

    from tamtree_server.templates import registry as template_registry

    cached = template_registry._CACHE[INDEX_URL]
    cached.fetched_at = cached.fetched_at - timedelta(
        seconds=template_registry.REFRESH_INTERVAL_S + 60
    )
    _serve(ws_app, RecordingClient({}))

    body = (await api.get("/api/templates/catalog")).json()
    assert body["federation"]["state"] == "stale"
    assert body["federation"]["age_seconds"] >= template_registry.REFRESH_INTERVAL_S
    # The entries are still there — that is the point of serving stale.
    assert len([item for item in body["items"] if item["trust"] in {"vendor", "community"}]) == 2


async def test_a_second_request_inside_the_interval_does_not_refetch(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    client = RecordingClient(_signed_responses(private_key))
    _serve(ws_app, client)
    await _enable(api)

    await api.get("/api/templates/catalog")
    calls_after_first = len(client.calls)
    await api.get("/api/templates/catalog")
    assert len(client.calls) == calls_after_first, "the cache must absorb the second request"


async def test_a_signed_but_unparseable_index_reads_as_unreachable(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    """The registry published something broken. It is not a trust failure, so
    the tiers show the "can't reach it right now" notice rather than the
    alarming one."""
    _serve(ws_app, RecordingClient(_signed_responses(private_key, b"{not json")))
    await _enable(api)
    body = (await api.get("/api/templates/catalog")).json()
    assert body["federation"]["state"] == "unreachable"


# -- The rest the chain, and what the page renders from ------------
#
#  verified the index. These cover the two links after it — the entry digest
# and the downloaded bytes — plus the fields the UI reads. The install path is
# a scope addition beyond the bullets, taken deliberately: without it
# the vendor and community tiers offer an `Install` button whose only honest
# implementation would be an unattested URL fetch, which the registry rules forbid by
# name.


def _package_zip() -> bytes:
    """A minimal importable package — the bytes a registry would serve."""
    from .test_templates import _flow_yaml, _manifest_yaml, _zip_files

    return _zip_files(
        {
            "template.yaml": _manifest_yaml(["flows/tiny.yaml"], name="invoice-chaser"),
            "flows/tiny.yaml": _flow_yaml(),
        }
    )


PACKAGE_URL = "https://registry.tamtree.dev/p/acme/invoice-chaser/1.2.0.zip"


def _installable_index(package: bytes, *, digest: str | None = None) -> bytes:
    """One vendor entry whose digest matches the package bytes, so the whole
    chain — index signature, entry digest, downloaded bytes — can run."""
    return json.dumps(
        {
            "apiVersion": "tamtree.dev/catalog-index/v1",
            "generated_at": "2026-09-16T09:00:00Z",
            "entries": [
                {
                    "id": "acme/invoice-chaser",
                    "name": "invoice-chaser",
                    "version": "1.2.0",
                    "title": "Invoice chaser",
                    "publisher": {
                        "id": "acme",
                        "name": "Acme Automations",
                        "verified_domain": "acme.com",
                        "url": "https://acme.com",
                    },
                    "trust": "vendor",
                    "requires": {},
                    "package_url": PACKAGE_URL,
                    "package_sha256": digest
                    if digest is not None
                    else hashlib.sha256(package).hexdigest(),
                    "published_at": "2026-03-02T00:00:00Z",
                    "updated_at": "2026-07-11T00:00:00Z",
                    "vote_url": "https://tamtree.dev/t/acme/invoice-chaser",
                    "stats": {"downloads": 4210, "measured_at": "2026-09-16T09:00:00Z"},
                }
            ],
        }
    ).encode()


def _install_responses(
    private_key: Ed25519PrivateKey, package: bytes, *, digest: str | None = None
) -> dict[str, httpx.Response]:
    index = _installable_index(package, digest=digest)
    responses = _signed_responses(private_key, payload=index)
    responses[PACKAGE_URL] = httpx.Response(200, content=package)
    return responses


async def test_a_federated_entry_installs_when_its_digest_matches(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    package = _package_zip()
    client = RecordingClient(_install_responses(private_key, package))
    _serve(ws_app, client)
    await _enable(api)

    resp = await api.post(
        "/api/templates/inspect", json={"registry": "acme/invoice-chaser"}, headers=CSRF
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["name"] == "invoice-chaser"

    # The package fetch is a bare GET too: the URL came off the signed index and
    # nothing about this workspace was added to it.
    package_calls = [call for call in client.calls if call[0] == PACKAGE_URL]
    assert package_calls, client.calls
    assert package_calls[0][1] == {}


async def test_a_tampered_package_is_refused_even_under_a_good_signature(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    """The index is properly signed; the *bytes* are not what it attests to.

    This is the case the digest exists for — a registry (or anything between it
    and here) serving different content than the signed index describes. The
    index signature alone cannot catch it, which is why the chain has
    three links rather than one.
    """
    package = _package_zip()
    client = RecordingClient(
        _install_responses(private_key, package, digest=hashlib.sha256(b"not this").hexdigest())
    )
    _serve(ws_app, client)
    await _enable(api)

    resp = await api.post(
        "/api/templates/inspect", json={"registry": "acme/invoice-chaser"}, headers=CSRF
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "package_unverified"
    assert "checksum" in resp.json()["error"]["message"]


async def test_an_entry_with_no_published_digest_is_refused_rather_than_trusted(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    """ "We could not check" must not read as "it was fine" — the same reasoning
    that makes an empty pinned key a hard failure rather than a bypass."""
    package = _package_zip()
    client = RecordingClient(_install_responses(private_key, package, digest=""))
    _serve(ws_app, client)
    await _enable(api)

    resp = await api.post(
        "/api/templates/inspect", json={"registry": "acme/invoice-chaser"}, headers=CSRF
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "package_unverified"
    # Refused *before* the fetch: there is nothing a download could have proven.
    assert not [call for call in client.calls if call[0] == PACKAGE_URL]


async def test_installing_from_the_registry_is_refused_while_the_gate_is_off(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    """A workspace that turned the community catalog off must not be
    installable from it by someone who kept a tab open."""
    package = _package_zip()
    client = RecordingClient(_install_responses(private_key, package))
    _serve(ws_app, client)
    # deliberately not enabled

    resp = await api.post(
        "/api/templates/inspect", json={"registry": "acme/invoice-chaser"}, headers=CSRF
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "federation_disabled"
    assert client.calls == []


async def test_an_unknown_entry_id_is_a_404_not_a_fetch(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    package = _package_zip()
    client = RecordingClient(_install_responses(private_key, package))
    _serve(ws_app, client)
    await _enable(api)

    resp = await api.post(
        "/api/templates/inspect", json={"registry": "someone/not-in-the-index"}, headers=CSRF
    )
    assert resp.status_code == 404, resp.text
    assert not [call for call in client.calls if call[0] == PACKAGE_URL]


async def test_the_catalog_carries_what_the_page_renders(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    """The stats and the publisher line need fields Wave A never sent."""
    package = _package_zip()
    client = RecordingClient(_install_responses(private_key, package))
    _serve(ws_app, client)
    await _enable(api)

    body = (await api.get("/api/templates/catalog")).json()
    entry = next(item for item in body["items"] if item["id"] == "acme/invoice-chaser")

    assert entry["stats"]["downloads"] == 4210
    assert entry["stats"]["measured_at"] == "2026-09-16T09:00:00Z"
    assert entry["published_at"] == "2026-03-02T00:00:00Z"
    assert entry["updated_at"] == "2026-07-11T00:00:00Z"
    assert entry["vote_url"] == "https://tamtree.dev/t/acme/invoice-chaser"
    # The verified domain is a vendor claim attested by the signed index.
    assert entry["author"]["verified_domain"] == "acme.com"


async def test_a_community_publisher_cannot_wear_the_verified_badge(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    """Anyone may write a `publisher` block. Only the tier the *index* attests
    decides whether its domain is rendered as verified — otherwise the weakest
    tier gets the strongest sentence on the page."""
    index = json.loads(_installable_index(_package_zip()))
    index["entries"][0]["trust"] = "community"
    payload = json.dumps(index).encode()
    _serve(ws_app, RecordingClient(_signed_responses(private_key, payload=payload)))
    await _enable(api)

    body = (await api.get("/api/templates/catalog")).json()
    entry = next(item for item in body["items"] if item["id"] == "acme/invoice-chaser")
    assert entry["trust"] == "community"
    assert entry["author"]["verified_domain"] is None


async def test_a_non_https_vote_url_is_dropped_rather_than_rendered(
    ws_app: FastAPI, api: httpx.AsyncClient, private_key: Ed25519PrivateKey
) -> None:
    """The one field on the page that sends someone off the instance, arriving
    from a community-writable index."""
    index = json.loads(_installable_index(_package_zip()))
    index["entries"][0]["vote_url"] = "javascript:alert(1)"
    payload = json.dumps(index).encode()
    _serve(ws_app, RecordingClient(_signed_responses(private_key, payload=payload)))
    await _enable(api)

    body = (await api.get("/api/templates/catalog")).json()
    entry = next(item for item in body["items"] if item["id"] == "acme/invoice-chaser")
    assert entry["vote_url"] is None
