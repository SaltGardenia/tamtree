"""What the conformance suite cannot reach: registration, auth, and naming.

The container suite next door owns behaviour against a real cluster. These are
the things a running OpenSearch would never tell you about — that the manifest
the inventory renders is the one the registry accepted, that a SigV4 request is
actually signed and signed *for the credential's region*, that an unsupported
endpoint is named rather than allowed to fail deep inside a k-NN mapping error,
and that a write is followed by a refresh. That last one matters more than it
looks: without the refresh the container suite fails intermittently in a way that
reads exactly like a ranking bug.
"""

from typing import Any

import pytest
import tamtree_vectorstore_opensearch as plugin
from tamtree_plugin_sdk import Chunk, CollectionWidthError, ExtensionManifest
from tamtree_plugin_sdk.vectorstore import (
    ChunkFetchable,
    ConnectionConfigurable,
    NeighborSearchable,
)
from tamtree_vectorstore_opensearch import (
    AUTH_MODES,
    OpenSearchAdapter,
    index_name,
    space_type_for,
)

BASIC = {"username": "admin", "password": "hunter2"}
SIGV4 = {
    "aws_access_key_id": "AKIAIOSFODNN7EXAMPLE",
    "aws_secret_access_key": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "aws_region_name": "eu-west-2",
}


@pytest.fixture(autouse=True)
def _clear_client_cache() -> Any:
    """The client cache is module state deliberately (one pool per configuration,
    not one per search). Tests must not inherit each other's."""
    plugin._CLIENTS.clear()
    yield
    plugin._CLIENTS.clear()


class _Indices:
    def __init__(self, recorder: list[tuple[str, dict[str, Any]]], exists: bool) -> None:
        self._recorder = recorder
        self._exists = exists

    async def exists(self, **kwargs: Any) -> bool:
        self._recorder.append(("indices.exists", kwargs))
        return self._exists

    async def create(self, **kwargs: Any) -> dict[str, Any]:
        self._recorder.append(("indices.create", kwargs))
        return {"acknowledged": True}

    async def delete(self, **kwargs: Any) -> dict[str, Any]:
        self._recorder.append(("indices.delete", kwargs))
        return {"acknowledged": True}

    async def get_mapping(self, **kwargs: Any) -> dict[str, Any]:
        self._recorder.append(("indices.get_mapping", kwargs))
        index = str(kwargs["index"])
        return {index: {"mappings": {"properties": {"embedding": {"dimension": 4}}}}}


class _FakeClient:
    """Records what the adapter asks OpenSearch to do, and answers nothing."""

    def __init__(self, *, exists: bool = True, held: int = 0) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.indices = _Indices(self.calls, exists)
        self._held = held

    async def count(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("count", kwargs))
        return {"count": self._held}

    async def bulk(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("bulk", kwargs))
        return {"errors": False, "items": []}

    async def delete_by_query(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("delete_by_query", kwargs))
        return {"deleted": 0}

    async def search(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("search", kwargs))
        return {"hits": {"hits": []}}

    def call(self, name: str) -> dict[str, Any]:
        matches = [kwargs for called, kwargs in self.calls if called == name]
        assert matches, f"{name} was never called (saw {[c for c, _ in self.calls]})"
        return matches[0]


def _bound(**overrides: Any) -> OpenSearchAdapter:
    params = {"url": "https://opensearch.internal:9200", "auth_mode": "basic", "index_prefix": "tt"}
    params.update(overrides)
    return OpenSearchAdapter().for_connection(params=params, credential=BASIC)


def _with_fake_client(
    monkeypatch: pytest.MonkeyPatch, adapter: OpenSearchAdapter, **kwargs: Any
) -> _FakeClient:
    client = _FakeClient(**kwargs)

    async def _client(self: OpenSearchAdapter) -> Any:
        return client

    monkeypatch.setattr(OpenSearchAdapter, "_client", _client)
    return client


# -- registration and the manifest --------------------------------------------


def test_it_declares_a_manifest_the_inventory_and_the_form_can_render() -> None:
    manifest = OpenSearchAdapter.manifest
    assert isinstance(manifest, ExtensionManifest)
    assert manifest.name == "opensearch" == OpenSearchAdapter.name
    assert manifest.tier == "code"
    assert manifest.group_label == "Bring your own"
    assert manifest.supports_probe is True


def test_capabilities_claim_scored_keyword_and_client_side_hybrid() -> None:
    """The badge and the flag have to agree: `native_keyword=True` is what makes
    this the one BYO store whose keyword half is BM25 rather than filter-grade,
    and `native_hybrid=False` is what routes hybrid through the shared weighted
    RRF so alpha means the same thing here as everywhere else."""
    assert OpenSearchAdapter.capabilities.native_keyword is True
    assert OpenSearchAdapter.capabilities.native_hybrid is False
    # The index binds its space_type at creation; core reads this to refuse a
    # metric change on a populated KB rather than let the row drift (D-K2).
    assert OpenSearchAdapter.capabilities.fixed_metric is True
    assert "scored keyword search" in OpenSearchAdapter.manifest.badges


def test_it_declares_the_optional_capabilities_it_implements() -> None:
    """`isinstance` is how core asks, so a missing method is a silently absent
    feature rather than an error."""
    adapter = OpenSearchAdapter()
    assert isinstance(adapter, ConnectionConfigurable)
    assert isinstance(adapter, NeighborSearchable)
    assert isinstance(adapter, ChunkFetchable)


def test_every_auth_mode_names_a_built_in_credential_type() -> None:
    """D-G6's other half: an adapter that requires a credential *type* nobody
    contributes asks the user to create something that does not exist. This
    plugin contributes none, because all three of these ship with the platform —
    three auth modes, zero new credential types, which is the reuse-over-invention
    rule paying off.

    Asserted against the literal names rather than against
    `tamtree_server.credential_types`: a plugin's own test suite must run with no
    Tamtree server installed, and importing one here would make that false.
    """
    declared = {requirement.type for requirement in OpenSearchAdapter.manifest.credentials}
    assert declared == set(plugin.CREDENTIAL_TYPE_BY_MODE.values())
    assert declared == {"basic_auth", "api_key", "aws_sigv4"}
    # Every mode but `none` reads a credential; `none` reads nothing.
    assert set(plugin.CREDENTIAL_TYPE_BY_MODE) == set(AUTH_MODES) - {"none"}


def test_no_credential_requirement_is_mandatory() -> None:
    """Exactly one of the three applies, and a connection carries one credential.
    Marking any of them required would make `validate_connection` demand all
    three before a connection could be saved at all."""
    assert all(not r.required for r in OpenSearchAdapter.manifest.credentials)


def test_the_auth_mode_reveals_one_credential_hint_at_a_time() -> None:
    """`display_options.show` is what lets a three-mode auth story render with no
    frontend code. If this ever needs a React component, the manifest is wrong."""
    revealed_by: set[tuple[str, ...]] = set()
    for field in OpenSearchAdapter.manifest.params:
        if not field.name.startswith("help_"):
            continue
        assert field.display_options is not None
        revealed_by.add(tuple(field.display_options["show"]["auth_mode"]))
    assert revealed_by == {(mode,) for mode in AUTH_MODES}


# -- naming, which is the tenancy boundary ------------------------------------


def test_the_index_name_is_prefix_workspace_kb() -> None:
    assert index_name("tt", "ws-1", "kb-1") == "tt_ws-1_kb-1"


def test_an_id_that_is_not_index_safe_keeps_its_own_index() -> None:
    """Sanitizing alone could map two tenants onto one index, which would be a
    tenancy breach rather than a cosmetic bug — so anything rewritten also
    carries a digest of the original."""
    first = index_name("tt", "Workspace One", "kb")
    second = index_name("tt", "Workspace/One", "kb")
    assert first != second
    assert first.startswith("tt_workspace-one-") and second.startswith("tt_workspace-one-")


def test_a_uuid_is_left_exactly_as_it_is() -> None:
    """Every real caller passes UUIDs, and an index a person can recognize in the
    OpenSearch dashboard is worth keeping."""
    ws = "0197f9c4-2b9c-7c31-9b26-1f6f3b9d4a11"
    kb = "0197f9c4-2b9c-7c31-9b26-1f6f3b9d4a12"
    assert index_name("tt", ws, kb) == f"tt_{ws}_{kb}"


@pytest.mark.parametrize(
    ("metric", "space"),
    [("cosine", "cosinesimil"), ("dot", "innerproduct"), ("l2", "l2")],
)
def test_every_platform_metric_maps_to_an_hnsw_space(metric: str, space: str) -> None:
    assert space_type_for(metric) == space


def test_an_unknown_metric_falls_back_rather_than_raising() -> None:
    """The metric arrives from a KB row. Refusing one a newer platform
    understands would take the knowledge base offline over a setting."""
    assert space_type_for("hamming") == "cosinesimil"


# -- auth ---------------------------------------------------------------------


def test_basic_auth_sends_the_credential_as_a_username_and_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        "opensearchpy.AsyncOpenSearch", lambda **kwargs: captured.update(kwargs) or object()
    )
    _bound()._build_client()
    assert captured["http_auth"] == ("admin", "hunter2")


def test_an_api_key_rides_in_the_header_the_credential_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`header_name` exists on the built-in `api_key` type precisely so a proxy
    that does not use `Authorization` needs no new credential type."""
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        "opensearchpy.AsyncOpenSearch", lambda **kwargs: captured.update(kwargs) or object()
    )
    adapter = OpenSearchAdapter().for_connection(
        params={"url": "https://os.internal", "auth_mode": "api_key"},
        credential={"api_key": "secret-token", "header_name": "X-Api-Key"},
    )
    adapter._build_client()
    assert captured["headers"] == {"X-Api-Key": "secret-token"}


def test_an_api_key_defaults_to_the_authorization_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        "opensearchpy.AsyncOpenSearch", lambda **kwargs: captured.update(kwargs) or object()
    )
    OpenSearchAdapter().for_connection(
        params={"url": "https://os.internal", "auth_mode": "api_key"},
        credential={"api_key": "secret-token"},
    )._build_client()
    assert captured["headers"] == {"Authorization": "secret-token"}


def test_sigv4_signs_the_request_for_the_credentials_region() -> None:
    """The one assertion that proves the Amazon OpenSearch Service path: a real
    SigV4 `Authorization` header, scoped to the region **from the credential
    payload** rather than from a param — splitting the two across two forms is
    how a connection ends up signed for the wrong region."""
    auth = plugin._sigv4_auth(SIGV4)
    headers = auth("GET", "https://search-x.eu-west-2.es.amazonaws.com/_cluster/health", None, {})
    authorization = headers["Authorization"]
    assert authorization.startswith("AWS4-HMAC-SHA256 ")
    assert "Credential=AKIAIOSFODNN7EXAMPLE/" in authorization
    # `.../<date>/<region>/<service>/aws4_request` — the region and the managed
    # domain's service name, both of which a Serverless collection would differ on.
    assert "/eu-west-2/es/aws4_request" in authorization


def test_a_session_token_is_carried_into_the_signature() -> None:
    auth = plugin._sigv4_auth({**SIGV4, "aws_session_token": "FQoGZXIvYXdzEExample"})
    headers = auth("GET", "https://search-x.eu-west-2.es.amazonaws.com/", None, {})
    assert headers["X-Amz-Security-Token"] == "FQoGZXIvYXdzEExample"


@pytest.mark.parametrize(
    ("mode", "credential", "missing"),
    [
        ("basic", {"username": "admin"}, "password"),
        ("api_key", {}, "api_key"),
        (
            "aws_sigv4",
            {k: v for k, v in SIGV4.items() if k != "aws_region_name"},
            "aws_region_name",
        ),
    ],
)
def test_a_credential_of_the_wrong_shape_is_refused_by_field(
    mode: str, credential: dict[str, str], missing: str
) -> None:
    """The mistake a user actually makes is picking the credential that belongs
    to another mode. "Authentication failed" would send them to the cluster's
    logs for something entirely in the form they just filled in."""
    with pytest.raises(ValueError, match=missing):
        OpenSearchAdapter().for_connection(
            params={"url": "https://os.internal", "auth_mode": mode}, credential=credential
        )


def test_no_auth_sends_no_credential_even_when_one_is_selected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cluster with the security plugin disabled has no credential to give —
    before `none` existed, such a cluster could not be connected at all."""
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        "opensearchpy.AsyncOpenSearch", lambda **kwargs: captured.update(kwargs) or object()
    )
    OpenSearchAdapter().for_connection(
        params={"url": "http://localhost:9200", "auth_mode": "none"}, credential={}
    )._build_client()
    assert "http_auth" not in captured and "headers" not in captured
    captured.clear()
    OpenSearchAdapter().for_connection(
        params={"url": "http://localhost:9200", "auth_mode": "none"}, credential=BASIC
    )._build_client()
    assert "http_auth" not in captured and "headers" not in captured


async def test_a_probe_with_no_auth_needs_no_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Info:
        async def info(self) -> dict[str, Any]:
            return {"cluster_name": "local", "version": {"number": "2.15.0"}}

    async def _client(self: OpenSearchAdapter) -> Any:
        return _Info()

    monkeypatch.setattr(OpenSearchAdapter, "_client", _client)
    result = await OpenSearchAdapter().probe(
        {"url": "http://localhost:9200", "auth_mode": "none"}, credential=None
    )
    # Reached with no credential at all; this fake cannot hold an index, so
    # the 3.3 round trip — not the missing credential — is what stops it.
    assert result["reachable"] is True and result["authenticated"] is None
    assert result["round_trip"] is False and "local" in result["detail"]


def test_an_unknown_auth_mode_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown authentication mode"):
        OpenSearchAdapter().for_connection(
            params={"url": "https://os.internal", "auth_mode": "kerberos"}, credential={}
        )


def test_the_template_instance_cannot_be_searched() -> None:
    """The registry instantiates the class with no arguments, so the registered
    object knows no endpoint. Building a client from it is a programming error
    and says so, rather than quietly pointing at localhost."""
    with pytest.raises(ValueError, match="template instance"):
        OpenSearchAdapter()._build_client()


async def test_the_client_is_cached_per_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    """`for_connection` runs per ingest and per search, so two adapters built
    from one connection must share a client — one built per search would open an
    aiohttp session per search and leak both it and its pool."""
    built: list[object] = []

    def _factory(**kwargs: Any) -> object:
        built.append(object())
        return built[-1]

    monkeypatch.setattr("opensearchpy.AsyncOpenSearch", _factory)
    first = await _bound()._client()
    assert await _bound()._client() is first
    assert len(built) == 1
    # A different configuration is a different client, not a reused one.
    assert await _bound(index_prefix="other")._client() is not first


def test_rotating_a_credential_gets_a_new_client() -> None:
    """The credential is part of a client's identity: a cache keyed on the URL
    alone would keep authenticating with the password the user just changed."""
    rotated = OpenSearchAdapter().for_connection(
        params={"url": "https://opensearch.internal:9200", "auth_mode": "basic"},
        credential={**BASIC, "password": "hunter3"},
    )
    assert _bound()._cache_key() != rotated._cache_key()


def test_the_cache_key_does_not_carry_the_secret_in_the_clear() -> None:
    assert "hunter2" not in _bound()._cache_key()


# -- probe --------------------------------------------------------------------


async def test_a_serverless_endpoint_is_named_rather_than_attempted() -> None:
    """v1 supports managed domains and self-managed clusters. Serverless is
    untested, and finding that out through a k-NN mapping error six steps later
    is the failure this answer exists to prevent."""
    result = await OpenSearchAdapter().probe(
        {"url": "https://abc123.us-east-1.aoss.amazonaws.com", "auth_mode": "aws_sigv4"},
        credential=SIGV4,
    )
    assert result["ok"] is False
    assert "Serverless" in result["detail"]


async def test_a_probe_with_the_wrong_credential_shape_says_which_field() -> None:
    result = await OpenSearchAdapter().probe(
        {"url": "https://os.internal", "auth_mode": "basic"}, credential={"username": "admin"}
    )
    assert result["ok"] is False and "password" in result["detail"]


async def test_a_probe_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """A green tick from a connection that was never tested is worse than no
    tick — and so is a 500 from the button that was supposed to tell you why."""

    async def _boom(self: OpenSearchAdapter) -> Any:
        raise OSError("connection refused")

    monkeypatch.setattr(OpenSearchAdapter, "_client", _boom)
    result = await OpenSearchAdapter().probe(
        {"url": "https://os.internal", "auth_mode": "basic"}, credential=BASIC
    )
    assert result["ok"] is False and "OSError" in result["detail"]
    # 3.1: the type and what to check, never the client's raw text.
    assert "connection refused" not in result["detail"]


# -- writes: the refresh, and the no-op on a forged tenant --------------------


async def test_an_upsert_refreshes_so_the_next_search_sees_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without this the container suite flakes in a way that looks exactly like a
    ranking bug: OpenSearch's default refresh interval is about a second, and
    every ingest that reports "indexed" then serves a query."""
    adapter = _bound()
    client = _with_fake_client(monkeypatch, adapter)
    await adapter.upsert(
        "ws", "kb", [Chunk(id="c1", document_id="d", ord=0, text="x", embedding=[1.0])]
    )
    assert client.call("bulk")["refresh"] is True


async def test_a_delete_refreshes_too(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = _bound()
    client = _with_fake_client(monkeypatch, adapter)
    await adapter.delete("ws", "kb", chunk_ids=["c1"])
    assert client.call("bulk")["refresh"] is True
    await adapter.delete("ws", "kb", document_id="d1")
    assert client.call("delete_by_query")["refresh"] is True


async def test_a_write_to_an_index_that_does_not_exist_is_a_no_op(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSearch auto-creates an index on write by default, which is precisely
    how a forged kb_id would become a real tenant. The existence check is what
    stops that."""
    adapter = _bound()
    client = _with_fake_client(monkeypatch, adapter, exists=False)
    await adapter.upsert(
        "ws", "kb", [Chunk(id="c1", document_id="d", ord=0, text="x", embedding=[1.0])]
    )
    await adapter.delete("ws", "kb", document_id="d")
    assert [name for name, _ in client.calls] == ["indices.exists", "indices.exists"]


async def test_every_search_filters_the_workspace_and_the_kb(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BC3 belt and braces. The per-KB index is the isolation guarantee; these
    filters are what make a hand-created index or a stray alias a miss rather
    than a leak."""
    adapter = _bound()
    client = _with_fake_client(monkeypatch, adapter)
    await adapter.dense_search("ws", "kb", [1.0], 3)
    await adapter.keyword_search("ws", "kb", "revenue", 3)
    await adapter.get_neighbors("ws", "kb", "doc", 2, 1)
    for called, kwargs in client.calls:
        if called != "search":
            continue
        clauses = kwargs["body"]["query"]["bool"]["filter"]
        assert {"term": {"workspace_id": "ws"}} in clauses
        assert {"term": {"kb_id": "kb"}} in clauses


async def test_a_metadata_filter_oversamples_the_knn_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The filter is applied after the k-NN clause has chosen its neighbours, so
    asking for exactly k would silently return fewer than k whenever a filter is
    set."""
    adapter = _bound()
    client = _with_fake_client(monkeypatch, adapter)
    await adapter.dense_search("ws", "kb", [1.0], 5)
    unfiltered = client.calls[-1][1]["body"]["query"]["bool"]["must"][0]["knn"]["embedding"]["k"]
    await adapter.dense_search("ws", "kb", [1.0], 5, {"lang": "en"})
    filtered = client.calls[-1][1]["body"]["query"]["bool"]["must"][0]["knn"]["embedding"]["k"]
    assert unfiltered == 5
    assert filtered > unfiltered


async def test_a_bulk_error_is_raised_and_a_missing_delete_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mapping mistake must be loud. Deleting a chunk that is already gone must
    not be — a bulk delete reports `not_found` with status 404 and no error, and
    treating that as a failure would make an ordinary re-delete an outage."""
    plugin._raise_for_bulk({"errors": True, "items": [{"delete": {"status": 404}}]})
    with pytest.raises(RuntimeError, match="rejected a bulk write"):
        plugin._raise_for_bulk(
            {"errors": True, "items": [{"index": {"error": {"type": "mapper_parsing_exception"}}}]}
        )


# -- TLS ----------------------------------------------------------------------
#
# Found by pointing the adapter at a real self-managed cluster: without these,
# any OpenSearch behind a private CA or the demo config's self-signed certificate
# is unreachable, and the failure reads as `CERTIFICATE_VERIFY_FAILED` — which
# looks like a wrong endpoint rather than a missing setting.


def _built(monkeypatch: pytest.MonkeyPatch, **params: Any) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    def _factory(**kwargs: Any) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("opensearchpy.AsyncOpenSearch", _factory)
    OpenSearchAdapter().for_connection(
        params={"url": "https://opensearch.internal:9200", "auth_mode": "basic", **params},
        credential=BASIC,
    )._build_client()
    return captured


def test_certificates_are_verified_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """The secure answer has to be the one you get by leaving the field alone."""
    assert _built(monkeypatch)["verify_certs"] is True


def test_verification_can_be_turned_off_for_a_test_cluster(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _built(monkeypatch, verify_certs=False)["verify_certs"] is False


def test_a_private_ca_bundle_is_passed_through(monkeypatch: pytest.MonkeyPatch) -> None:
    """The better answer than turning verification off, and the one most
    self-managed clusters actually need."""
    captured = _built(monkeypatch, ca_cert_path="/etc/ssl/certs/internal-ca.pem")
    assert captured["ca_certs"] == "/etc/ssl/certs/internal-ca.pem"
    assert captured["verify_certs"] is True


def test_a_ca_bundle_is_ignored_when_verification_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Passing a bundle to a client that checks nothing would read, in a config
    dump, as a verified connection."""
    captured = _built(monkeypatch, verify_certs=False, ca_cert_path="/etc/ssl/ca.pem")
    assert "ca_certs" not in captured


def test_plain_http_carries_no_tls_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sending `verify_certs` to an http:// host is noise in the config that
    invites the reader to think something is being verified."""
    captured: dict[str, Any] = {}

    def _factory(**kwargs: Any) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("opensearchpy.AsyncOpenSearch", _factory)
    OpenSearchAdapter().for_connection(
        params={"url": "http://opensearch.internal:9200", "auth_mode": "basic"},
        credential=BASIC,
    )._build_client()
    assert "verify_certs" not in captured


def test_turning_verification_back_on_gets_a_new_client() -> None:
    """TLS settings are part of a client's identity: a cache keyed without them
    would keep serving the client that was still skipping the check."""

    def _adapter(**params: Any) -> OpenSearchAdapter:
        return OpenSearchAdapter().for_connection(
            params={"url": "https://os.internal", "auth_mode": "basic", **params},
            credential=BASIC,
        )

    assert _adapter()._cache_key() != _adapter(verify_certs=False)._cache_key()
    assert _adapter()._cache_key() != _adapter(ca_cert_path="/etc/ssl/ca.pem")._cache_key()


def test_the_tls_fields_are_declared_on_the_manifest() -> None:
    """Otherwise `validate_connection` refuses them as unknown keys and the
    connection cannot be saved at all — declared params are the whole form."""
    declared = {field.name for field in OpenSearchAdapter.manifest.params}
    assert {"verify_certs", "ca_cert_path"} <= declared


async def test_a_populated_index_of_another_width_is_refused_not_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fake maps a width of 4; asking for 8 with chunks held must not drop it."""
    adapter = _bound()
    client = _with_fake_client(monkeypatch, adapter, held=3)
    with pytest.raises(CollectionWidthError) as refused:
        await adapter.ensure_collection("ws", "kb", 8)
    assert (refused.value.stored_dim, refused.value.requested_dim) == (4, 8)
    assert "indices.delete" not in [name for name, _ in client.calls]
    assert "indices.create" not in [name for name, _ in client.calls]


async def test_not_even_an_empty_index_of_another_width_is_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2.17.0: core drops an index it means to replace (`CollectionLifecycle`);
    `ensure_collection` never does."""
    adapter = _bound()
    client = _with_fake_client(monkeypatch, adapter, held=0)
    with pytest.raises(CollectionWidthError):
        await adapter.ensure_collection("ws", "kb", 8)
    names = [name for name, _ in client.calls]
    assert "indices.delete" not in names and "indices.create" not in names


async def test_the_same_width_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = _bound()
    client = _with_fake_client(monkeypatch, adapter, held=3)
    await adapter.ensure_collection("ws", "kb", 4)
    names = [name for name, _ in client.calls]
    assert "count" not in names and "indices.delete" not in names


def test_a_probe_failure_never_echoes_the_clients_raw_text() -> None:
    """3.1: a client's message can quote an internal address or a response
    body; the probe says what to do and names the error type only."""
    from tamtree_vectorstore_opensearch import _probe_failure

    class ConnectionError(Exception):
        pass

    detail = _probe_failure(ConnectionError("dial tcp 10.0.3.7:9200: refused; body=<secret>"))
    assert "10.0.3.7" not in detail and "secret" not in detail
    assert "ConnectionError" in detail


def _first_trusted_pem() -> str:
    """A real CA certificate to load: the first one in certifi's bundle."""
    from pathlib import Path

    import certifi

    bundle = Path(certifi.where()).read_text(encoding="ascii")
    end = "-----END CERTIFICATE-----"
    start = bundle.index("-----BEGIN CERTIFICATE-----")
    return bundle[start : bundle.index(end, start) + len(end)]


def test_a_pasted_ca_bundle_is_trusted_and_wins_over_a_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """4.8 (3.4): a Tamtree that cannot be handed a file can still trust a
    private CA, by pasting the PEM into the connection."""
    import ssl

    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        "opensearchpy.AsyncOpenSearch", lambda **kwargs: captured.update(kwargs) or object()
    )
    OpenSearchAdapter().for_connection(
        params={
            "url": "https://os.internal",
            "auth_mode": "basic",
            "ca_cert_path": "/etc/ignored.pem",
            "ca_cert_pem": _first_trusted_pem(),
        },
        credential=BASIC,
    )._build_client()
    assert isinstance(captured["ssl_context"], ssl.SSLContext)
    assert "ca_certs" not in captured


# -- health (UX review 2026-12-13) ----------------------------------------------


async def test_health_reports_a_reachable_cluster(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = _bound()
    client = _with_fake_client(monkeypatch, adapter)

    async def info(**kwargs: Any) -> dict[str, Any]:
        client.calls.append(("info", kwargs))
        return {"version": {"number": "2.15.0"}}

    client.info = info  # type: ignore[attr-defined]
    health = await adapter.health()
    assert health.ok is True
    assert health.latency_ms is not None
    # A health check never searches: it is run often.
    assert [name for name, _ in client.calls] == ["info"]


async def test_health_says_an_unreachable_cluster_is_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError

    adapter = _bound()
    client = _with_fake_client(monkeypatch, adapter)

    async def info(**kwargs: Any) -> dict[str, Any]:
        raise OpenSearchConnectionError(
            "N/A", "connect to opensearch.internal:9200 refused", OSError()
        )

    client.info = info  # type: ignore[attr-defined]
    health = await adapter.health()
    assert health.ok is False
    # What to do, never the client's raw text with its internal address.
    assert "opensearch.internal" not in health.detail
    assert "Could not reach the cluster" in health.detail


async def test_its_own_indices_are_not_offered_for_attaching(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _bound()
    client = _with_fake_client(monkeypatch, adapter)

    async def get_alias(**kwargs: Any) -> dict[str, Any]:
        return {".kibana_1": {}, "tt_ws_kb": {}, "products": {}}

    client.indices.get_alias = get_alias  # type: ignore[attr-defined]
    assert await adapter.list_collections("ws") == ["products"]
