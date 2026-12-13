"""OpenSearch `VectorStoreAdapter` (§17.5) — the bring-your-own remote hybrid store.

The only BYO store in the set with **both** halves of hybrid retrieval done
properly: HNSW k-NN over a `knn_vector` field, and BM25 with **real scores** over
an analyzed `text` field. Every other remote adapter has to fake one of the two,
which is why this one has the strongest hybrid retrieval of the remote stores.

**Configured per connection, not per process** (D-K12). Like every vector store
since knowledge-plugins A6, this adapter registers unconditionally as a
*template* instance that knows no endpoint,
and `for_connection()` hands back an instance bound to one workspace's row: its
URL, its auth mode, its credential, its index prefix. That is what makes the same
Tamtree instance serve two workspaces pointing at two different clusters.

**Tenant isolation is by construction, twice over.** Postgres RLS does not reach
an external cluster, so isolation is a naming invariant first: every KB lives in
its own index `{prefix}_{workspace_id}_{kb_id}`. A caller scoped to workspace B
that forges workspace A's `kb_id` addresses `{prefix}_{B}_{kb_A}`, which was never
created — every read returns `[]` and every write is a no-op, because writes check
`indices.exists` first rather than letting OpenSearch auto-create on index. On top
of that, **every query also filters `workspace_id` and `kb_id`** as `term` clauses
(BC3). The index name alone would be enough; the filters cost nothing and mean a
misconfigured alias or a hand-created index cannot become a leak.

**Hybrid is fused client-side, on purpose.** OpenSearch can fuse server-side with a
normalization-processor search pipeline, and that is deliberately *not* used here:
the base class's weighted RRF keeps the alpha weighting ("Keywords to Meaning")
**identical to every other store**, so one fusion behaviour holds platform-wide and
the retrieval-quality suite means the same thing everywhere it runs. A search
pipeline would be a single-round-trip *optimization* — worth doing one day, behind
a version gate — never a correctness upgrade. Do not "fix" this.

**Supported in v1:** self-managed clusters (basic auth, a header API key, or no
auth at all where the security plugin is disabled) and
**Amazon OpenSearch Service** (SigV4, reusing the existing `aws_sigv4` credential
type built for Bedrock — no new credential machinery for three auth modes).

**Not supported in v1, and said out loud rather than failed obscurely:**
OpenSearch **Serverless** (`*.aoss.amazonaws.com` — untested; the probe names it),
and server-side hybrid pipelines (above). The local Compose OpenSearch profile is
scoped to v1.1 and is not part of this distribution.

**Installed as an extra**, not by default: `pip install tamtree-server[opensearch]`.
A default install boots with pgvector only, which is what keeps the D10 microkernel
claim literally true.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import TYPE_CHECKING, Any, ClassVar, Final

from tamtree_plugin_sdk import (
    AdapterCapabilities,
    AttachedMapping,
    Chunk,
    ClientCache,
    CollectionInfo,
    CollectionMetricError,
    CollectionWidthError,
    CredentialRequirement,
    ExtensionManifest,
    ParamField,
    ParamOption,
    ProviderHealth,
    ScoredChunk,
    StoreProbe,
    VectorStoreAdapterBase,
)
from tamtree_plugin_sdk.vectorstore import attached_chunk

if TYPE_CHECKING:
    from opensearchpy import AsyncOpenSearch

__all__ = [
    "AUTH_MODES",
    "PLUGIN_NAME",
    "OpenSearchAdapter",
    "index_name",
    "space_type_for",
]

PLUGIN_NAME = "tamtree-vectorstore-opensearch"
STORE_NAME = "opensearch"

#: The platform's default distance metric, spelled out rather than imported: the
#: plugin SDK facade re-exports `AdapterCapabilities` and `Chunk` but not
#: `DEFAULT_DISTANCE_METRIC`, and the Qdrant reference writes the same literal
#: into its own signature for the same reason. It is the default of a Protocol
#: method's keyword argument, so it has to be a literal here either way.
DEFAULT_DISTANCE_METRIC: Final = "cosine"

AUTH_BASIC: Final = "basic"
AUTH_API_KEY: Final = "api_key"
AUTH_SIGV4: Final = "aws_sigv4"
#: A cluster with the security plugin disabled — the local Docker image run with
#: `DISABLE_SECURITY_PLUGIN=true`, or a dev cluster behind a private network.
#: Without it such a cluster cannot be connected at all: every other mode refuses
#: a connection that carries no credential, and there is none to give.
AUTH_NONE: Final = "none"
AUTH_MODES: Final[tuple[str, ...]] = (AUTH_BASIC, AUTH_API_KEY, AUTH_SIGV4, AUTH_NONE)

#: The credential type each credentialed auth mode reads — every mode but
#: `none`. All three already exist — the point of §3.5 (reuse over invention):
#: three credentialed modes, zero new credential types.
CREDENTIAL_TYPE_BY_MODE: Final[dict[str, str]] = {
    AUTH_BASIC: "basic_auth",
    AUTH_API_KEY: "api_key",
    AUTH_SIGV4: "aws_sigv4",
}

#: 3.4: what the connection form calls each mode's credential slot.
_CREDENTIAL_LABEL: Final[dict[str, str]] = {
    AUTH_BASIC: "Basic auth credential",
    AUTH_API_KEY: "API key credential",
    AUTH_SIGV4: "AWS SigV4 credential",
}

#: The `aws_sigv4` payload keys this adapter reads, mirroring
#: `tamtree_server.credential_types.AWS_SIGV4_RUNTIME_KEYS` — the same four the
#: Bedrock path resolves through `aws_credential_params()`. Copied rather than
#: imported: a plugin may not import `tamtree_server` (import-linter Rule 7), and
#: the shape is the credential type's, which is stable vocabulary. The reserved
#: AssumeRole fields (`aws_role_arn`, `aws_external_id`) are ignored here for the
#: same reason they are there — stored in v1, not yet honoured.
AWS_SIGV4_KEYS: Final[tuple[str, ...]] = (
    "aws_access_key_id",
    "aws_secret_access_key",
    "aws_session_token",
    "aws_region_name",
)

#: KB distance metric → OpenSearch k-NN `space_type`. Every one of the three
#: metrics the platform offers (D-K2) has an HNSW space here, which is why the
#: mapping is written in full — see `ensure_collection` for the reason v1 only
#: ever creates indexes in the default one.
_SPACE_TYPE: Final[dict[str, str]] = {
    "cosine": "cosinesimil",
    "dot": "innerproduct",
    "l2": "l2",
}
_METRIC_OF_SPACE: Final[dict[str, str]] = {space: metric for metric, space in _SPACE_TYPE.items()}

#: Index names are lowercase and exclude `\ / * ? " < > | ,` and whitespace, and
#: may not begin with `-`, `_` or `+`. Workspace and KB ids are UUIDs and already
#: satisfy this; `_segment` handles anything else without ever colliding.
_UNSAFE = re.compile(r"[^a-z0-9._-]")

#: How many clients one process keeps alive. Each holds an aiohttp session and a
#: connection pool, and `for_connection` runs per ingest and per search, so the
#: client cannot be built there (the contract says as much). A workspace has one
#: or two connections; this is sized for many workspaces on one instance, and the
#: oldest is closed rather than leaked when the bound is reached.
_CLIENT_CACHE_MAX: Final = 32
#: 3.5a: chunks per page in `iter_chunks`.
_ITER_PAGE: Final = 500

#: 3.5a: one client per configuration, oldest out, closed only once no adapter
#: that leased it is alive. It used to evict the *newest* entry, and close it
#: under the request that had just built it.
_CLIENTS: ClientCache[Any] = ClientCache(
    close=lambda client: client.close(), max_size=_CLIENT_CACHE_MAX
)


def space_type_for(metric: str) -> str:
    """The HNSW `space_type` for a KB distance metric (D-K2).

    An unknown metric falls back to the default rather than raising: the metric
    reaches an adapter from a KB row, and refusing an unfamiliar one would take a
    knowledge base offline over a setting a newer platform understands.
    """
    return _SPACE_TYPE.get(metric, _SPACE_TYPE[DEFAULT_DISTANCE_METRIC])


def _segment(value: str) -> str:
    """One id, as an index-name segment that is still unique.

    A UUID passes through untouched, which is every real caller and keeps the
    index name readable in the OpenSearch dashboard. Anything OpenSearch would
    refuse is rewritten **and given a digest of the original**, because a
    rewrite that merely substituted characters could map two different tenants
    onto one index — a naming collision that is a tenancy breach, not a cosmetic
    bug.
    """
    safe = _UNSAFE.sub("-", value.lower())
    if safe == value:
        return safe
    return f"{safe}-{hashlib.sha1(value.encode()).hexdigest()[:12]}"


def index_name(prefix: str, workspace_id: str, kb_id: str) -> str:
    """`{prefix}_{workspace}_{kb}` — the per-KB index, and the tenancy boundary."""
    return f"{_segment(prefix)}_{_segment(workspace_id)}_{_segment(kb_id)}"


class OpenSearchAdapter(VectorStoreAdapterBase):
    """OpenSearch adapter — one index per (workspace, kb).

    The registry instantiates this class with no arguments, so the registered
    object is a *template*: it can describe itself (manifest), test a candidate
    configuration (`probe`) and mint bound instances (`for_connection`), and it
    deliberately cannot search anything, because it has no endpoint. Every search
    method therefore runs on an instance `for_connection` built.
    """

    name = STORE_NAME
    # `native_keyword=True` and it means it: `keyword_search` is a BM25 `match`
    # with real relevance scores, not the filter-grade candidate fetch a store
    # without a lexical index has to settle for.
    #
    # `native_hybrid=False` is a choice, not a limitation — see the module
    # docstring. The base class's weighted RRF is what keeps alpha meaning the same
    # thing here as it does on pgvector.
    #
    # `fixed_metric=True`: the `space_type` is written into the index mapping
    # when the index is created and OpenSearch cannot change it in place, so core
    # refuses a metric change on a populated KB rather than letting the KB row
    # claim one distance function while the cluster computes another (D-K2).
    capabilities = AdapterCapabilities(native_hybrid=False, native_keyword=True, fixed_metric=True)

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name=STORE_NAME,
        display_name="OpenSearch",
        description=(
            "Bring your own OpenSearch cluster. HNSW k-NN for meaning and scored "
            "BM25 for keywords, fused with the same weighted RRF every Tamtree "
            "store uses. Self-managed or Amazon OpenSearch Service."
        ),
        group_label="Bring your own",
        badges=["remote hybrid", "scored keyword search"],
        params=[
            ParamField(
                name="url",
                label="Endpoint",
                type="string",
                required=True,
                description=(
                    "https://opensearch.internal:9200, or your Amazon OpenSearch "
                    "Service domain endpoint. Serverless (aoss) is not supported yet."
                ),
            ),
            ParamField(
                name="auth_mode",
                label="Authentication",
                type="options",
                required=True,
                default=AUTH_BASIC,
                options=[
                    ParamOption(value=AUTH_BASIC, label="Username and password"),
                    ParamOption(value=AUTH_API_KEY, label="API key header"),
                    ParamOption(value=AUTH_SIGV4, label="AWS SigV4 (Amazon OpenSearch Service)"),
                    ParamOption(value=AUTH_NONE, label="None (security plugin disabled)"),
                ],
                description="Then choose the credential of the matching type below.",
            ),
            ParamField(
                name="index_prefix",
                label="Index prefix",
                type="string",
                default="tt",
                description=(
                    "Indexes are named {prefix}_{workspace}_{kb}. Change it only to "
                    "share a cluster with something else that owns tt_* already."
                ),
            ),
            # TLS. A self-managed OpenSearch is very often behind a private CA or
            # the demo config's self-signed certificate, and without these the
            # adapter cannot reach one at all — it fails with a bare
            # CERTIFICATE_VERIFY_FAILED that reads like the endpoint being wrong.
            # Both default to the secure answer, so a hosted domain with a public
            # certificate needs neither.
            ParamField(
                name="ca_cert_path",
                label="CA certificate path",
                type="string",
                description=(
                    "Path on the Tamtree server to the PEM bundle that signed the "
                    "cluster's certificate. Leave empty for a publicly trusted one."
                ),
                display_options={"show": {"verify_certs": [True]}},
            ),
            # 4.8 (3.4): the PEM itself, for a Tamtree that cannot be handed a
            # file (hosted, or a container with no volume for it). A CA is
            # public, so it is a parameter, not a credential; the one
            # credential a connection carries stays the auth mode's.
            ParamField(
                name="ca_cert_pem",
                label="CA certificate (PEM)",
                # `code`: several lines, kept as pasted.
                type="code",
                description=(
                    "Or paste the PEM bundle itself, from -----BEGIN CERTIFICATE----- "
                    "on. Used instead of the path when both are set."
                ),
                display_options={"show": {"verify_certs": [True]}},
            ),
            ParamField(
                name="verify_certs",
                label="Verify the TLS certificate",
                type="boolean",
                default=True,
                description=(
                    "Turn this off only for a local or test cluster. It disables "
                    "certificate checking, so the connection is no longer protected "
                    "against interception."
                ),
            ),
            # Three notices, each visible for exactly one auth mode. This is the
            # `display_options.show` mechanism doing the work a hand-written
            # React toggle was drafted to do: a three-mode auth story that renders
            # correctly with **no frontend code at all**. If you find yourself
            # writing a component for this, the manifest is wrong.
            *(
                ParamField(
                    name=f"help_{mode}",
                    label="Credential",
                    type="notice",
                    description=hint,
                    display_options={"show": {"auth_mode": [mode]}},
                )
                for mode, hint in (
                    (AUTH_BASIC, "Select a Basic auth credential (username + password)."),
                    (
                        AUTH_API_KEY,
                        "Select an API key credential. Its header name defaults to "
                        "Authorization; set one on the credential to send a different header.",
                    ),
                    (
                        AUTH_SIGV4,
                        "Select an AWS SigV4 credential. The region is read from the "
                        "credential's AWS region field, so set it there.",
                    ),
                    (
                        AUTH_NONE,
                        "No credential is sent — leave the credential fields empty. Use "
                        "this only for a local or test cluster with the security plugin "
                        "disabled: anyone who can reach the endpoint can read every index.",
                    ),
                )
            ),
        ],
        # One requirement per credentialed mode, none of them required, because
        # at most one applies and the connection carries a single credential. Non-required is
        # what keeps `validate_connection` from demanding all three; the adapter
        # refuses at `for_connection` if the one the chosen mode needs is absent,
        # and the probe surfaces that before anything is saved.
        credentials=[
            # 3.4: each slot shows only under its own mode, so the form offers
            # (and sends) the one credential the chosen mode reads.
            CredentialRequirement(
                type=credential_type,
                required=False,
                label=_CREDENTIAL_LABEL[mode],
                display_options={"show": {"auth_mode": [mode]}},
            )
            for mode, credential_type in CREDENTIAL_TYPE_BY_MODE.items()
        ],
        supports_probe=True,
    )

    def __init__(
        self,
        url: str = "",
        *,
        auth_mode: str = AUTH_BASIC,
        index_prefix: str = "tt",
        credential: dict[str, str] | None = None,
        verify_certs: bool = True,
        ca_cert_path: str = "",
        ca_cert_pem: str = "",
    ) -> None:
        self._url = url.rstrip("/")
        self._auth_mode = auth_mode
        self._index_prefix = index_prefix or "tt"
        self._credential = dict(credential or {})
        self._verify_certs = verify_certs
        self._ca_cert_path = ca_cert_path
        self._ca_cert_pem = ca_cert_pem.strip()

    # -- configuration (D-K12) ------------------------------------------------

    def for_connection(
        self, *, params: dict[str, Any], credential: dict[str, str]
    ) -> OpenSearchAdapter:
        """An adapter bound to one connection's row.

        A new instance rather than a mutated one: a single process serves every
        workspace, and an adapter that reconfigured itself in place would answer
        the wrong cluster for whichever request lost the race. Cheap, as the
        contract requires — the expensive part is the client, which is cached
        per configuration rather than built here.

        `params` has already been validated against this manifest, so the keys
        are known to exist. The credential is checked here because the manifest
        cannot express "required, but only in one mode".
        """
        auth_mode = str(params.get("auth_mode") or AUTH_BASIC)
        if auth_mode not in AUTH_MODES:
            raise ValueError(
                f"unknown authentication mode {auth_mode!r} — expected one of "
                f"{', '.join(AUTH_MODES)}"
            )
        _require_credential(auth_mode, credential)
        return OpenSearchAdapter(
            str(params.get("url") or ""),
            auth_mode=auth_mode,
            index_prefix=str(params.get("index_prefix") or "tt"),
            credential=credential,
            # Absent means verify, which is the safe reading of a missing value
            # as well as the declared default.
            verify_certs=params.get("verify_certs", True) is not False,
            ca_cert_path=str(params.get("ca_cert_path") or ""),
            ca_cert_pem=str(params.get("ca_cert_pem") or ""),
        )

    async def probe(
        self, config: dict[str, Any], *, credential: dict[str, str] | None
    ) -> dict[str, Any]:
        """Test a candidate connection **before** it is saved (G9).

        Answers three questions in one round trip: can we reach it, does the
        credential work, and what version is it — because a cluster too old for
        `knn_vector` is a failure worth naming now rather than at first ingest.
        Serverless is refused up front, by endpoint shape, rather than allowed to
        fail somewhere deep in a k-NN mapping error.
        """
        url = str(config.get("url") or "")
        auth_mode = str(config.get("auth_mode") or AUTH_BASIC)
        if _looks_serverless(url):
            return {
                "ok": False,
                "detail": (
                    "This looks like an OpenSearch Serverless (aoss) endpoint, which "
                    "this adapter does not support yet — it needs a managed domain or "
                    "a self-managed cluster."
                ),
            }
        if auth_mode not in AUTH_MODES:
            return {"ok": False, "detail": f"Unknown authentication mode {auth_mode!r}."}
        try:
            _require_credential(auth_mode, credential or {})
        except ValueError as error:
            return {"ok": False, "detail": str(error)}
        probe_adapter = OpenSearchAdapter(
            url,
            auth_mode=auth_mode,
            index_prefix=str(config.get("index_prefix") or "tt"),
            credential=credential or {},
            verify_certs=config.get("verify_certs", True) is not False,
            ca_cert_path=str(config.get("ca_cert_path") or ""),
            ca_cert_pem=str(config.get("ca_cert_pem") or ""),
        )
        # 3.3 (`StoreProbe`): what a knowledge base needs, not just an answer.
        # OpenSearch's k-NN takes up to 16,000 dimensions and these metrics.
        found = StoreProbe(
            ok=False, max_dims=16_000, metrics=["cosine", "dot", "l2"], keyword="scored"
        )
        try:
            client = await probe_adapter._client()
            info: dict[str, Any] = dict(await client.info())
        except Exception as error:
            status = getattr(error, "status_code", None)
            return found.model_copy(
                update={
                    "reachable": status in (401, 403, 404),
                    "authenticated": False if status in (401, 403) else None,
                    "detail": _probe_failure(error),
                }
            ).model_dump()
        version = str(dict(info.get("version") or {}).get("number") or "unknown")
        cluster = str(info.get("cluster_name") or "unknown")
        found = found.model_copy(
            update={
                "reachable": True,
                "authenticated": None if auth_mode == AUTH_NONE else True,
                "version": version,
            }
        )
        # The whole job, through this adapter's own code, on a throwaway index
        # that is removed whatever happens: a credential that can read but not
        # create indices passed the old `GET /` and failed at the first ingest.
        workspace, kb = "probe", uuid.uuid4().hex
        index = probe_adapter._index(workspace, kb)
        try:
            await probe_adapter.ensure_collection(workspace, kb, 4)
            marker = Chunk(
                id=str(uuid.uuid4()),
                document_id="probe",
                ord=0,
                text="tamtree connection probe",
                embedding=[1.0, 0.0, 0.0, 0.0],
            )
            await probe_adapter.upsert(workspace, kb, [marker])
            hits = await probe_adapter.dense_search(workspace, kb, [1.0, 0.0, 0.0, 0.0], 1)
        except Exception as error:
            return found.model_copy(
                update={
                    "round_trip": False,
                    "detail": (
                        f"Reached cluster {cluster!r}, but could not create, write and search a"
                        f" test index ({type(error).__name__}). Check this credential may"
                        " manage indices."
                    ),
                }
            ).model_dump()
        finally:
            with contextlib.suppress(Exception):
                await client.indices.delete(index=index)
        if [hit.chunk.id for hit in hits] != [marker.id]:
            return found.model_copy(
                update={
                    "round_trip": False,
                    "detail": f"Reached cluster {cluster!r}, but a test document was not found.",
                }
            ).model_dump()
        return {
            **found.model_copy(
                update={
                    "ok": True,
                    "round_trip": True,
                    "detail": (
                        f"Connected to cluster {cluster!r}, OpenSearch {version}. Created, wrote"
                        " to, searched and removed a test index."
                    ),
                }
            ).model_dump(),
            "capabilities": {"native_hybrid": False, "native_keyword": True},
        }

    # -- client ---------------------------------------------------------------

    def _cache_key(self) -> str:
        """A stable key for this configuration that holds no secret in the clear.

        The credential is part of the identity of a client — rotating a password
        must not keep signing requests with the old one — but a cache key is a
        dict key that ends up in memory dumps and, one careless log line later, in
        a log. Hashing keeps the identity and drops the secret.
        """
        material = "\x00".join(
            [
                self._url,
                self._auth_mode,
                self._index_prefix,
                # TLS settings are part of a client's identity too: turning
                # verification back on must not keep reusing the client that had
                # it off.
                str(self._verify_certs),
                self._ca_cert_path,
                self._ca_cert_pem,
            ]
            + [f"{key}={self._credential[key]}" for key in sorted(self._credential)]
        )
        return hashlib.sha256(material.encode()).hexdigest()

    async def health(self) -> ProviderHealth:
        """A cheap reachability probe for a saved connection: `GET /`, no search.

        The SDK's `HealthCheckable`. Without it the knowledge base header had
        nothing to go on and showed an OpenSearch store as answering while the
        cluster was down.
        """
        if not self._url:
            return ProviderHealth(ok=False, detail="no URL configured")
        started = time.monotonic()
        try:
            client = await self._client()
            await client.info()
        except Exception as error:
            return ProviderHealth(ok=False, detail=_probe_failure(error))
        return ProviderHealth(ok=True, latency_ms=(time.monotonic() - started) * 1000)

    async def _client(self) -> AsyncOpenSearch:
        """The cached client for this configuration, built on first use.

        Cached because `for_connection` runs per ingest and per search: building
        an `AsyncOpenSearch` per call would open an aiohttp session per call and
        leak both the session and its pool.
        """
        client: AsyncOpenSearch = _CLIENTS.lease(
            (self._cache_key(),), self._build_client, holder=self
        )
        return client

    def _build_client(self) -> AsyncOpenSearch:
        from opensearchpy import AsyncOpenSearch

        if not self._url:
            raise ValueError(
                "this OpenSearch adapter has no endpoint — it is the registry's "
                "template instance; call for_connection() to bind one"
            )
        kwargs: dict[str, Any] = {"hosts": [self._url], "timeout": 30, "max_retries": 2}
        if self._url.startswith("https://"):
            kwargs["verify_certs"] = self._verify_certs
            # Suppress the client's own "you disabled verification" warning only
            # because the manifest field already says so, in the form, at the
            # moment the choice is made.
            kwargs["ssl_show_warn"] = False
            if self._verify_certs and self._ca_cert_pem:
                # 4.8: the pasted bundle wins over a path.
                import ssl

                kwargs["ssl_context"] = ssl.create_default_context(cadata=self._ca_cert_pem)
            elif self._verify_certs and self._ca_cert_path:
                kwargs["ca_certs"] = self._ca_cert_path
        if self._auth_mode == AUTH_BASIC:
            kwargs["http_auth"] = (
                self._credential.get("username", ""),
                self._credential.get("password", ""),
            )
        elif self._auth_mode == AUTH_API_KEY:
            # The `api_key` credential type carries an optional `header_name`
            # precisely so a vendor that does not use `Authorization` is
            # expressible without a new type. OpenSearch itself has no API-key
            # concept; this is the header a proxy or a security plugin in front
            # of it expects.
            header = self._credential.get("header_name") or "Authorization"
            kwargs["headers"] = {header: self._credential.get("api_key", "")}
        elif self._auth_mode == AUTH_SIGV4:
            kwargs["http_auth"] = _sigv4_auth(self._credential)
        # AUTH_NONE sends nothing, even if a credential was left selected: the
        # mode is the user's statement of how the cluster is secured.
        return AsyncOpenSearch(**kwargs)

    # -- index lifecycle ------------------------------------------------------

    def _index(self, workspace_id: str, kb_id: str) -> str:
        return index_name(self._index_prefix, workspace_id, kb_id)

    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None:
        """Create the KB's index with a k-NN mapping, if it is not there already.

        **Created in the default metric's space**, because `ensure_collection`
        carries `dim` and no metric. Since 2.17.0 core creates a generation's
        index through `create`, which carries the KB's metric; this remains for
        a caller that only knows the width.

        OpenSearch will not change a `knn_vector` dimension in place. A
        mismatched `dimension` raises `CollectionWidthError` and the index is
        never dropped, not even an empty one (2.17.0): the width only changes
        with the embedding model, dropping a populated index would delete every
        other document's vectors to index this one, and core drops an index it
        means to replace through `drop`.
        """
        client = await self._client()
        index = self._index(workspace_id, kb_id)
        if bool(await client.indices.exists(index=index)):
            mapped, _space = await self._mapped_shape(index)
            if mapped != dim:
                raise CollectionWidthError(index, stored_dim=int(mapped or 0), requested_dim=dim)
            return
        await self._create_index(index, dim, DEFAULT_DISTANCE_METRIC)

    # -- CollectionLifecycle (2.17.0) ------------------------------------------

    async def create(self, workspace_id: str, key: str, dim: int, metric: str) -> None:
        """Create the index at `dim` in `metric`'s space, idempotently. The
        `space_type` is fixed at creation, which is why it is honoured here."""
        index = self._index(workspace_id, key)
        if await self._exists(index):
            await self._check_shape(index, dim, metric)
            return
        await self._create_index(index, dim, metric)

    async def drop(self, workspace_id: str, key: str) -> None:
        index = self._index(workspace_id, key)
        if not await self._exists(index):
            return
        client = await self._client()
        try:
            await client.indices.delete(index=index)
        except Exception:
            if await self._exists(index):
                raise  # dropped by someone else in between is fine; anything else is not

    async def count(self, workspace_id: str, key: str) -> int:
        index = self._index(workspace_id, key)
        if not await self._exists(index):
            return 0
        client = await self._client()
        return int(dict(await client.count(index=index)).get("count", 0))

    async def describe(self, workspace_id: str, key: str) -> CollectionInfo | None:
        index = self._index(workspace_id, key)
        if not await self._exists(index):
            return None
        dim, space = await self._mapped_shape(index)
        return CollectionInfo(
            dim=int(dim or 0),
            metric=_METRIC_OF_SPACE.get(space or ""),
            count=await self.count(workspace_id, key),
            fields=await self._mapped_fields(index),
        )

    # -- 2.18.0 (ADR D3): attached indices, read through a mapping ----------

    async def list_collections(self, workspace_id: str) -> list[str]:
        client = await self._client()
        aliases: dict[str, Any] = dict(await client.indices.get_alias(index="*"))
        # System and hidden indices (`.kibana`, `.opendistro…`) are not knowledge,
        # and this adapter's own `{prefix}_…` indices are managed knowledge bases.
        own = f"{_segment(self._index_prefix)}_"
        return sorted(
            name for name in aliases if not name.startswith(".") and not name.startswith(own)
        )

    async def _attached_shape(self, name: str) -> tuple[dict[str, dict[str, Any]], list[str]]:
        """The index's k-NN vector fields (name -> mapping) and its other fields."""
        client = await self._client()
        mapping: dict[str, Any] = dict(await client.indices.get_mapping(index=name))
        properties: dict[str, Any] = dict(
            dict(dict(mapping.get(name) or {}).get("mappings") or {}).get("properties") or {}
        )
        vectors = {
            field: dict(spec)
            for field, spec in properties.items()
            if dict(spec).get("type") == "knn_vector"
        }
        return vectors, sorted(field for field in properties if field not in vectors)

    async def describe_collection(self, workspace_id: str, name: str) -> CollectionInfo | None:
        if not await self._exists(name):
            return None
        vectors, fields = await self._attached_shape(name)
        first = next(iter(vectors.values()), {})
        space = dict(first.get("method") or {}).get("space_type")
        client = await self._client()
        return CollectionInfo(
            dim=int(first.get("dimension") or 0),
            metric=_METRIC_OF_SPACE.get(str(space or "")),
            count=int(dict(await client.count(index=name)).get("count", 0)),
            fields=fields,
            vectors=sorted(vectors),
        )

    async def search_attached(
        self,
        workspace_id: str,
        name: str,
        query_vector: list[float],
        k: int,
        mapping: AttachedMapping,
        *,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]:
        if not await self._exists(name):
            return []
        field = mapping.vector
        if not field:
            vectors, _ = await self._attached_shape(name)
            field = next(iter(vectors), "")
        if not field:
            return []
        terms = [{"term": {key: value}} for key, value in (filters or {}).items()]
        inner_k = max(k * 4, 20) if terms else k
        body: dict[str, Any] = {
            "size": k,
            "_source": {"excludes": [field]},
            "query": {
                "bool": {
                    "must": [{"knn": {field: {"vector": list(query_vector), "k": inner_k}}}],
                    **({"filter": terms} if terms else {}),
                }
            },
        }
        client = await self._client()
        response: dict[str, Any] = dict(await client.search(index=name, body=body))
        hits: list[ScoredChunk] = []
        for hit in dict(response.get("hits") or {}).get("hits") or []:
            chunk = attached_chunk(str(hit.get("_id")), dict(hit.get("_source") or {}), mapping)
            if chunk is not None:
                hits.append(ScoredChunk(chunk=chunk, score=float(hit.get("_score") or 0.0)))
        return hits

    async def scroll_attached(
        self,
        workspace_id: str,
        name: str,
        mapping: AttachedMapping,
        *,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[Chunk], str | None]:
        if not await self._exists(name):
            return [], None
        start = int(cursor or 0)
        vectors, _ = await self._attached_shape(name)
        client = await self._client()
        response: dict[str, Any] = dict(
            await client.search(
                index=name,
                body={
                    "from": start,
                    "size": limit,
                    "sort": ["_doc"],
                    "_source": {"excludes": list(vectors)},
                    "query": {"match_all": {}},
                },
            )
        )
        raw = dict(response.get("hits") or {}).get("hits") or []
        chunks = [
            chunk
            for hit in raw
            if (
                chunk := attached_chunk(
                    str(hit.get("_id")), dict(hit.get("_source") or {}), mapping
                )
            )
        ]
        return chunks, (str(start + limit) if len(raw) == limit else None)

    async def _create_index(self, index: str, dim: int, metric: str) -> None:
        client = await self._client()
        try:
            await client.indices.create(index=index, body=_index_body(dim, metric))
        except Exception:
            # Raced: created between the check and here. Success if it has the
            # shape asked for, else the shape error.
            if not await self._exists(index):
                raise
            await self._check_shape(index, dim, metric)

    async def _check_shape(self, index: str, dim: int, metric: str) -> None:
        mapped, space = await self._mapped_shape(index)
        if mapped != dim:
            raise CollectionWidthError(index, stored_dim=int(mapped or 0), requested_dim=dim)
        if space is not None and space != space_type_for(metric):
            raise CollectionMetricError(
                index, stored_metric=_METRIC_OF_SPACE.get(space, space), requested_metric=metric
            )

    async def _properties(self, index: str) -> dict[str, Any]:
        client = await self._client()
        mapping: dict[str, Any] = dict(await client.indices.get_mapping(index=index))
        return dict(dict(mapping.get(index) or {}).get("mappings", {}).get("properties", {}) or {})

    async def _mapped_shape(self, index: str) -> tuple[int | None, str | None]:
        embedding = dict((await self._properties(index)).get("embedding") or {})
        dimension = embedding.get("dimension")
        space = dict(embedding.get("method") or {}).get("space_type")
        return (None if dimension is None else int(dimension)), (
            None if space is None else str(space)
        )

    async def _mapped_fields(self, index: str) -> list[str]:
        return sorted(await self._properties(index))

    async def _exists(self, index: str) -> bool:
        client = await self._client()
        return bool(await client.indices.exists(index=index))

    # -- writes ---------------------------------------------------------------

    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Chunk]) -> None:
        """Index the chunks, keyed on the chunk id so a re-ingest updates.

        `_id = chunk.id` is what makes a second upsert of the same chunk a
        replacement rather than a duplicate — no client-side id mapping is needed
        because OpenSearch document ids are arbitrary strings.
        """
        documents = [chunk for chunk in chunks if chunk.embedding is not None]
        if not documents:
            return
        index = self._index(workspace_id, kb_id)
        # A missing index means a (workspace, kb) that was never established for
        # this caller — a forged kb_id, say. No-op, and never auto-create: index
        # auto-creation on write is exactly how a forged id would become a real
        # tenant here.
        if not await self._exists(index):
            return
        body: list[dict[str, Any]] = []
        for chunk in documents:
            body.append({"index": {"_index": index, "_id": chunk.id}})
            body.append(
                {
                    "chunk_id": chunk.id,
                    "workspace_id": workspace_id,
                    "kb_id": kb_id,
                    "document_id": chunk.document_id,
                    "ord": chunk.ord,
                    "text": chunk.text,
                    "embedding": list(chunk.embedding or []),
                    "metadata": chunk.metadata,
                }
            )
        client = await self._client()
        # `refresh=True` rather than waiting for the ~1s refresh interval: the
        # conformance suite searches immediately after writing, and so does every
        # ingest that reports "indexed" and then serves a query. Without it the
        # tests flake in a way that reads exactly like a ranking bug.
        _raise_for_bulk(await client.bulk(body=body, refresh=True))

    async def delete(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        document_id: str | None = None,
        chunk_ids: list[str] | None = None,
    ) -> None:
        index = self._index(workspace_id, kb_id)
        if not await self._exists(index):
            return
        client = await self._client()
        if chunk_ids is not None:
            if not chunk_ids:
                return
            body: list[dict[str, Any]] = [
                {"delete": {"_index": index, "_id": chunk_id}} for chunk_id in chunk_ids
            ]
            _raise_for_bulk(await client.bulk(body=body, refresh=True))
            return
        # Either one document, or — with neither filter — the whole KB, which is
        # the purge core runs before a KB is deleted or repointed.
        clauses = _scope(workspace_id, kb_id)
        if document_id is not None:
            clauses.append({"term": {"document_id": document_id}})
        await client.delete_by_query(
            index=index,
            body={"query": {"bool": {"filter": clauses}}},
            refresh=True,
            conflicts="proceed",
        )

    async def delete_document_except(
        self, workspace_id: str, kb_id: str, document_id: str, keep_chunk_ids: Sequence[str]
    ) -> None:
        """`DocumentPrunable` (2.16.0): the document's chunks minus the ones just
        written, so a re-index upserts first and prunes after."""
        index = self._index(workspace_id, kb_id)
        if not await self._exists(index):
            return
        client = await self._client()
        query: dict[str, Any] = {
            "filter": [*_scope(workspace_id, kb_id), {"term": {"document_id": document_id}}]
        }
        if keep_chunk_ids:
            query["must_not"] = [{"ids": {"values": list(keep_chunk_ids)}}]
        await client.delete_by_query(
            index=index, body={"query": {"bool": query}}, refresh=True, conflicts="proceed"
        )

    # -- reads ----------------------------------------------------------------

    async def dense_search(
        self,
        workspace_id: str,
        kb_id: str,
        embedding: list[float],
        k: int,
        filters: dict[str, Any] | None = None,
        *,
        metric: str = DEFAULT_DISTANCE_METRIC,
    ) -> list[ScoredChunk]:
        """HNSW k-NN over the `embedding` field.

        `metric` is accepted and ignored — see `fixed_metric` above. The index
        binds its `space_type` at creation, so honouring a per-search metric would
        mean answering a dot-product query with cosine neighbours while claiming
        otherwise. Scores are OpenSearch's, which are higher-is-better for every
        space type, as the contract requires.
        """
        metadata = _metadata_filters(filters)
        # The metadata filter is applied *after* the k-NN clause has picked its
        # neighbours, so ask for more of them when one is present or a filtered
        # search silently returns fewer than k. The tenant filters need no such
        # allowance: within a per-KB index they match everything.
        inner_k = max(k * 4, 20) if metadata else k
        body = {
            "size": k,
            "query": {
                "bool": {
                    "must": [{"knn": {"embedding": {"vector": embedding, "k": inner_k}}}],
                    "filter": _scope(workspace_id, kb_id) + metadata,
                }
            },
        }
        return await self._search(workspace_id, kb_id, body)

    async def keyword_search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        k: int,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]:
        """BM25 over the analyzed `text` field — real scores, not filter-grade.

        A plain `match`, which is OR across the query's terms after analysis: a
        chunk matching some of them still ranks, which is the behaviour hybrid
        recall wants. This is the capability the `scored keyword search` badge
        claims and the reason this adapter can check RRF parity that the other
        remote stores cannot.
        """
        if not query.strip():
            return []
        body = {
            "size": k,
            "query": {
                "bool": {
                    "must": [{"match": {"text": {"query": query}}}],
                    "filter": _scope(workspace_id, kb_id) + _metadata_filters(filters),
                }
            },
        }
        return await self._search(workspace_id, kb_id, body)

    async def get_neighbors(
        self,
        workspace_id: str,
        kb_id: str,
        document_id: str,
        ord: int,
        radius: int,
    ) -> list[Chunk]:
        """The chunks either side of a hit, within one document (D-K4).

        A filtered search rather than a k-NN one: this is a lookup by position, so
        there is no query vector to supply and no score to discard. `document_id`
        and `ord` are top-level fields for exactly this reason — inside `metadata`
        they would be unreachable from a range query.
        """
        if radius <= 0:
            return []
        index = self._index(workspace_id, kb_id)
        if not await self._exists(index):
            return []
        clauses = _scope(workspace_id, kb_id)
        clauses.append({"term": {"document_id": document_id}})
        clauses.append({"range": {"ord": {"gte": ord - radius, "lte": ord + radius}}})
        client = await self._client()
        response: dict[str, Any] = dict(
            await client.search(
                index=index,
                body={
                    "size": 2 * radius + 1,
                    "query": {"bool": {"filter": clauses}},
                    "sort": [{"ord": "asc"}],
                },
                _source_excludes="embedding",
            )
        )
        chunks = [_chunk_from_source(hit["_source"]) for hit in _hits(response)]
        # The hit itself falls inside the range; the caller already has it.
        return [chunk for chunk in chunks if chunk.ord != ord]

    async def iter_chunks(
        self, workspace_id: str, kb_id: str, *, document_id: str | None = None
    ) -> AsyncIterator[Chunk]:
        """`ChunkIterable` (3.5a): every chunk of the KB, or of one document, in
        `(document_id, ord)` order, without vectors, a page at a time.

        `search_after` on a full sort rather than `from`, which OpenSearch caps
        at 10,000 and re-scores from the start on every page. `chunk_id` breaks
        any tie, so no page boundary can skip or repeat a chunk."""
        index = self._index(workspace_id, kb_id)
        if not await self._exists(index):
            return
        client = await self._client()
        clauses = _scope(workspace_id, kb_id)
        if document_id is not None:
            clauses.append({"term": {"document_id": document_id}})
        after: list[Any] | None = None
        while True:
            body: dict[str, Any] = {
                "size": _ITER_PAGE,
                "query": {"bool": {"filter": clauses}},
                "sort": [{"document_id": "asc"}, {"ord": "asc"}, {"chunk_id": "asc"}],
            }
            if after is not None:
                body["search_after"] = after
            response: dict[str, Any] = dict(
                await client.search(index=index, body=body, _source_excludes="embedding")
            )
            hits = _hits(response)
            for hit in hits:
                yield _chunk_from_source(hit["_source"])
            if len(hits) < _ITER_PAGE:
                return
            after = list(hits[-1]["sort"])

    async def get_chunks(
        self, workspace_id: str, kb_id: str, chunk_ids: Sequence[str]
    ) -> list[Chunk]:
        """The named chunks, for graph expansion (D-K13, P10.2).

        `mget` rather than a search: the ids are known, so there is nothing to
        score and nothing to page. An id this KB does not hold comes back as an
        absence rather than an error — a chunk deleted since the graph was built
        is a stale edge, not a bad request.
        """
        if not chunk_ids:
            return []
        index = self._index(workspace_id, kb_id)
        if not await self._exists(index):
            return []
        client = await self._client()
        response: dict[str, Any] = dict(
            await client.mget(
                index=index, body={"ids": list(chunk_ids)}, _source_excludes="embedding"
            )
        )
        chunks: list[Chunk] = []
        for doc in response.get("docs") or []:
            source = doc.get("_source")
            if not doc.get("found") or source is None:
                continue
            # Belt and braces with the per-KB index (BC3): these ids arrive from
            # `kb_chunk_entities`, a table the cluster knows nothing about, so
            # nothing about the caller's scope is inherited from whatever chose
            # them.
            if source.get("workspace_id") != workspace_id or source.get("kb_id") != kb_id:
                continue
            chunks.append(_chunk_from_source(source))
        return chunks

    async def _search(
        self, workspace_id: str, kb_id: str, body: dict[str, Any]
    ) -> list[ScoredChunk]:
        index = self._index(workspace_id, kb_id)
        if not await self._exists(index):
            return []
        client = await self._client()
        response: dict[str, Any] = dict(
            await client.search(index=index, body=body, _source_excludes="embedding")
        )
        return [
            ScoredChunk(chunk=_chunk_from_source(hit["_source"]), score=float(hit["_score"]))
            for hit in _hits(response)
        ]


def _require_credential(auth_mode: str, credential: dict[str, str]) -> None:
    """Refuse a mode whose credential is missing or the wrong shape.

    Named by *field*, because the failure a user actually makes is picking the
    credential belonging to another mode — three selectors are offered and only
    one is right. "Authentication failed" would send them to the cluster's logs
    for a mistake that is entirely in the form they just filled in.
    """
    if auth_mode == AUTH_NONE:
        return
    required = {
        AUTH_BASIC: ("username", "password"),
        AUTH_API_KEY: ("api_key",),
        AUTH_SIGV4: ("aws_access_key_id", "aws_secret_access_key", "aws_region_name"),
    }[auth_mode]
    missing = [field for field in required if not credential.get(field)]
    if missing:
        wanted = CREDENTIAL_TYPE_BY_MODE[auth_mode]
        raise ValueError(
            f"the {auth_mode!r} authentication mode needs a {wanted!r} credential "
            f"carrying {', '.join(missing)}"
        )


def _sigv4_auth(credential: dict[str, str]) -> Any:
    """SigV4 request signing from an `aws_sigv4` credential payload.

    The region comes from the credential, not from a param: it is a property of
    where the keys are valid, and splitting the two across two forms is how a
    connection ends up signed for the wrong region. Same four keys the Bedrock
    path reads (`AWS_SIGV4_KEYS`).

    `service="es"` — the managed-domain service name. Serverless signs against
    `aoss` and is refused before this is reached.
    """
    from opensearchpy import AWSV4SignerAsyncAuth

    payload = {key: credential[key] for key in AWS_SIGV4_KEYS if credential.get(key)}
    return AWSV4SignerAsyncAuth(
        _StaticCredentials(
            access_key=payload["aws_access_key_id"],
            secret_key=payload["aws_secret_access_key"],
            token=payload.get("aws_session_token"),
        ),
        payload["aws_region_name"],
        service="es",
    )


class _StaticCredentials:
    """The three attributes botocore's `SigV4Auth` reads, and nothing else.

    A `botocore.credentials.Credentials` would do, but it carries a refresh
    machinery that means nothing for keys handed over already decrypted, and
    constructing one is the only reason this plugin would import botocore at all.
    The signer's own comment says it will call `get_frozen_credentials()` when it
    exists; not defining it is what says "these never refresh".
    """

    __slots__ = ("access_key", "method", "secret_key", "token")

    def __init__(self, *, access_key: str, secret_key: str, token: str | None) -> None:
        self.access_key = access_key
        self.secret_key = secret_key
        self.token = token
        self.method = "tamtree-credential"


def _looks_serverless(url: str) -> bool:
    """OpenSearch Serverless collections live on `*.aoss.amazonaws.com`."""
    return ".aoss." in url.lower()


def _probe_failure(error: Exception) -> str:
    """One sentence a person can act on, for the failures that actually happen.

    Never the client's raw text (3.1): it can quote an internal address or a
    response body, which turns a probe into a way to map a network."""
    status = getattr(error, "status_code", None)
    if status in (401, 403):
        return "The cluster refused this credential — check the mode matches the credential type."
    if status == 404:
        return "Reached the endpoint, but it does not answer as an OpenSearch cluster."
    name = type(error).__name__
    if "SSL" in name or "Certificate" in name:
        return (
            "The cluster's TLS certificate was not accepted — check the CA path, or turn off"
            " certificate checks for a test cluster."
        )
    if "Timeout" in name:
        return "The cluster did not answer in time."
    return f"Could not reach the cluster at that address ({name})."


def _scope(workspace_id: str, kb_id: str) -> list[dict[str, Any]]:
    """The two filters on **every** query (BC3).

    Redundant with the per-KB index by design. The index name is the isolation
    guarantee; these are what make a hand-created index or a misconfigured alias
    a miss rather than a leak.
    """
    return [
        {"term": {"workspace_id": workspace_id}},
        {"term": {"kb_id": kb_id}},
    ]


def _metadata_filters(filters: dict[str, Any] | None) -> list[dict[str, Any]]:
    """`term` clauses for a metadata equality filter (P6.7).

    Chunk metadata is a nested object, so keys address `metadata.<key>`. The
    index's dynamic template maps every string under `metadata` to `keyword`,
    which is what makes an exact `term` match work on a multi-word value —
    against the default text mapping it would silently match nothing.
    """
    if not filters:
        return []
    return [{"term": {f"metadata.{key}": value}} for key, value in filters.items()]


def _index_body(dim: int, metric: str = DEFAULT_DISTANCE_METRIC) -> dict[str, Any]:
    """The per-KB index: one k-NN field, one analyzed text field, the rest exact.

    No `engine` is named in the HNSW method. OpenSearch picks its own default
    (nmslib on 2.x, faiss on 3.x), both of which support all three space types —
    naming one would be a version gate bought for nothing.
    """
    return {
        "settings": {"index": {"knn": True}},
        "mappings": {
            "dynamic_templates": [
                {
                    "metadata_strings": {
                        "path_match": "metadata.*",
                        "match_mapping_type": "string",
                        "mapping": {"type": "keyword"},
                    }
                }
            ],
            "properties": {
                "embedding": {
                    "type": "knn_vector",
                    "dimension": dim,
                    "method": {
                        "name": "hnsw",
                        "space_type": space_type_for(metric),
                    },
                },
                # The standard analyzer, which is what makes BM25 scoring real
                # rather than the substring matching a `keyword` field would give.
                "text": {"type": "text", "analyzer": "standard"},
                "chunk_id": {"type": "keyword"},
                "workspace_id": {"type": "keyword"},
                "kb_id": {"type": "keyword"},
                "document_id": {"type": "keyword"},
                "ord": {"type": "integer"},
                "metadata": {"type": "object"},
            },
        },
    }


def _hits(response: dict[str, Any]) -> list[dict[str, Any]]:
    return list(dict(response.get("hits") or {}).get("hits") or [])


def _raise_for_bulk(response: Any) -> None:
    """Surface a bulk write failure instead of letting it look like a bad ranking.

    Only items carrying an `error` count: a bulk *delete* of an id the index does
    not hold reports `not_found` with status 404 and no error, and treating that
    as a failure would make deleting an already-deleted chunk an outage.
    """
    body = dict(response or {})
    if not body.get("errors"):
        return
    for item in body.get("items") or []:
        for outcome in dict(item).values():
            error = dict(outcome or {}).get("error")
            if error:
                raise RuntimeError(f"OpenSearch rejected a bulk write: {error}")


def _chunk_from_source(source: Any) -> Chunk:
    doc = dict(source or {})
    return Chunk(
        id=str(doc["chunk_id"]),
        document_id=str(doc["document_id"]),
        ord=int(doc["ord"]),
        text=str(doc["text"]),
        # Never round-tripped: `_source_excludes` drops it on every read, because
        # a chunk is fetched to be read or ranked, not to be re-embedded.
        embedding=None,
        metadata=doc.get("metadata") or {},
    )
