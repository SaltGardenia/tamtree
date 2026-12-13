"""G10 — `tamtree new plugin` / `tamtree new extension --declarative`.

The two authoring tiers each get a scaffold, and which families accept which
tier comes from **one** place: `SUPPORTED_TIERS` (§17.8's capability matrix in
machine-readable form). Asking for a tier a family does not support is refused
with the matrix's own reason, which is what makes the matrix operational rather
than decorative.

A wrong stub is worse than no stub — it is what every third party copies, and the
two traps encoded here both *pass boot* and fail at use, so neither the
registry's `isinstance` nor a render test would catch them:

1. **`KnowledgeSource.fetch` is a coroutine that returns an async iterator**, not
   an async generator. `async def fetch(...)` with a bare `yield` is an async
   generator, and `KnowledgeSourceContract` does `await source.fetch(...)`, which
   raises `TypeError: object async_generator can't be used in 'await'
   expression`. The correct shape — awaits in the outer coroutine, an inner
   `async def generate()`, `return generate()` — is what both built-ins use.
   (The spec listed `SkillSource` here too; its `fetch` returns a plain
   `list[SkillDocument]`, so the trap cannot arise there.)

2. **The canonical-id families need an explicit `name`.** `PluginRegistry`
   registers under `getattr(instance, "name", entry_point.name)`, but resolution
   for three families goes through a different attribute: nodes resolve by
   `manifest.name`, knowledge and skill sources by `kind`. Without
   `name = <that id>` the extension registers under the entry-point name and
   every lookup misses — silently, with no error anywhere. The other families
   that declare no `name` are correct as they are: for them the entry-point name
   *is* the id, and adding one would be the mistake.

Kept beside `scaffold.py` rather than inside it: that module is ~400 lines of
project templates already, and the per-family table below is a second, larger
one. Same package, same `tamtree new` verb, same rendering contract (a pure
path→content map that the CLI writes to disk).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from tamtree_plugin_sdk.groups import (
    ENTRY_POINT_GROUPS,
    GROUP_CHUNK_ENRICHERS,
    GROUP_CHUNKERS,
    GROUP_CREDENTIAL_PROVIDERS,
    GROUP_CREDENTIAL_SETUP,
    GROUP_CREDENTIAL_TYPES,
    GROUP_CURATED_BACKENDS,
    GROUP_DOCUMENT_PARSERS,
    GROUP_EMBEDDING_PROVIDERS,
    GROUP_EVAL_JUDGES,
    GROUP_FUNCTION_PROVIDERS,
    GROUP_GUARDRAILS,
    GROUP_KNOWLEDGE_PROVIDERS,
    GROUP_KNOWLEDGE_SOURCES,
    GROUP_MEMORY_STORES,
    GROUP_NODES,
    GROUP_PLUGINS,
    GROUP_QUERY_TRANSFORMS,
    GROUP_RECORD_SOURCES,
    GROUP_RERANKERS,
    GROUP_SEARCH_PROVIDERS,
    GROUP_SKILL_SOURCES,
    GROUP_TELEMETRY_EXPORTERS,
    GROUP_TOOLS,
    GROUP_VECTOR_STORES,
    RESERVED_ENTRY_POINT_GROUPS,
)
from tamtree_plugin_sdk.plugin_manifest import KIND_BY_GROUP, plugin_settings_prefix
from tamtree_plugin_sdk.tiers import ExtensionTier

from tamtree_server.scaffold import ScaffoldError, slug_to_package, validate_name

__all__ = [
    "FAMILIES",
    "TIERS",
    "declarative_gap",
    "family_group",
    "render_declarative_extension_scaffold",
    "render_plugin_scaffold",
    "scaffold_blocker",
    "scaffold_command",
    "tier_refusal",
]

# The family name a user types is the entry-point group without its prefix —
# the same vocabulary `/api/extensions` puts in its URLs. Derived, never a second
# list: a family added to `ENTRY_POINT_GROUPS` is scaffoldable the same day.
_PREFIX = "tamtree."
FAMILIES: dict[str, str] = {
    group.removeprefix(_PREFIX): group
    for group in sorted(ENTRY_POINT_GROUPS)
    if group not in RESERVED_ENTRY_POINT_GROUPS and group != GROUP_PLUGINS
}


def family_group(family: str) -> str:
    """The entry-point group a family name refers to, or `ScaffoldError`."""
    group = FAMILIES.get(family)
    if group is None:
        reserved = f"{family}" in {g.removeprefix(_PREFIX) for g in RESERVED_ENTRY_POINT_GROUPS}
        if reserved:
            raise ScaffoldError(
                f"family {family!r} is reserved and not implemented in v1 (D9) — "
                "there is no authoring path for it, so a scaffold would be a lie"
            )
        raise ScaffoldError(f"unknown family {family!r} (known: {', '.join(sorted(FAMILIES))})")
    return group


# Both authoring tiers, in a fixed order so anything enumerating them (the
# `/api/extensions/scaffolds` inventory) is deterministic. Sorted, so the order
# is a fact rather than an editorial choice.
TIERS: tuple[ExtensionTier, ...] = ("code", "declarative")


def scaffold_command(family: str, tier: ExtensionTier, name: str = "<name>") -> str:
    """The exact `tamtree new …` invocation that scaffolds `family` at `tier`.

    One definition, three readers: the refusal hint below, the CLI's own
    `new plugin` / `new extension --declarative` argument shape, and the
    `/api/extensions/scaffolds` inventory the studio's Develop tab renders. A
    second, hand-written copy is exactly how a documented command drifts from
    the one the CLI actually accepts.
    """
    if tier == "code":
        return f"tamtree new plugin {name} --family {family}"
    return f"tamtree new extension {name} --declarative --family {family}"


def tier_refusal(family: str, group: str, tier: ExtensionTier) -> str | None:
    """Why §17.8's capability matrix forbids this family/tier pair, or `None`."""
    from tamtree_plugin_sdk.tiers import SUPPORTED_TIERS

    supported = SUPPORTED_TIERS.get(group, frozenset())
    if tier in supported:
        return None
    other: ExtensionTier = "code" if tier == "declarative" else "declarative"
    hint = f"use `{scaffold_command(family, other)}` instead"
    return (
        f"family {family!r} does not support the {tier} tier "
        f"(supported: {', '.join(sorted(supported)) or 'none'}) — §17.8's capability "
        f"matrix says why. {hint if other in supported else 'This family is not authorable.'}"
    )


# The declarative tier renders a §17.10 resource YAML, and only `KnowledgeSource`
# has a resource schema so far — so several families the matrix *does* allow the
# tier for still cannot be scaffolded today. Stated once, so the refusal in
# `render_declarative_extension_scaffold` and any inventory of what `tamtree new`
# can actually do cannot disagree about which.
_DECLARATIVE_RESOURCE_GROUPS: frozenset[str] = frozenset({GROUP_KNOWLEDGE_SOURCES})


def declarative_gap(family: str, group: str) -> str | None:
    """Why a matrix-allowed declarative pair still has no scaffold, or `None`."""
    if group in _DECLARATIVE_RESOURCE_GROUPS:
        return None
    # The "only X" list is read off `_DECLARATIVE_RESOURCE_GROUPS` itself, not
    # retyped — a second group added there without updating a hardcoded name
    # here is exactly the kind of drift this whole module exists to prevent.
    scaffoldable = ", ".join(
        f"`{name}`" for name, g in sorted(FAMILIES.items()) if g in _DECLARATIVE_RESOURCE_GROUPS
    )
    return (
        f"family {family!r} supports the declarative tier, but no resource schema "
        f"ships for it yet — only {scaffoldable} can be scaffolded declaratively "
        "today. Track §17.10 for the rest."
    )


def scaffold_blocker(family: str, tier: ExtensionTier) -> str | None:
    """Why `tamtree new` refuses this pair today, or `None` when it works.

    Composes the two distinct reasons — the matrix forbidding the tier outright,
    and the tier being allowed but having no template yet — in the order the
    render functions themselves check them, so this answer and theirs cannot
    disagree. `ScaffoldError` for an unknown family, as `family_group` does.
    """
    group = family_group(family)
    refusal = tier_refusal(family, group, tier)
    if refusal is not None:
        return refusal
    return declarative_gap(family, group) if tier == "declarative" else None


def _require_tier(family: str, group: str, tier: ExtensionTier) -> None:
    """Refuse a family/tier pair the capability matrix does not allow."""
    refusal = tier_refusal(family, group, tier)
    if refusal is not None:
        raise ScaffoldError(refusal)


# -- the per-family table ------------------------------------------------------


@dataclass(frozen=True)
class _Family:
    """Everything the code-tier templates need to know about one family."""

    protocol: str  # the SDK Protocol the stub implements
    contract: str  # the `tamtree_plugin_sdk.testing` base its test subclasses
    factory: str  # the contract base's factory method to override
    body: str  # the stub implementation, `__CLASS__`/`__NAME__`-templated
    imports: tuple[str, ...] = ()  # names imported from `tamtree_plugin_sdk`
    # Third-party distributions the stub imports directly. pydantic arrives
    # transitively with the SDK, but a package that imports a name declares it:
    # a transitive pin is not a promise, and the day the SDK stops re-exporting
    # it the author's build breaks for a reason nothing in their tree explains.
    dependencies: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()  # minimal `tamtree-plugin.toml` permissions
    entry_point_target: str = "__PKG__:__CLASS__"
    # True where resolution keys on something other than the registered name, so
    # the stub must set `name` explicitly (trap 2). Recorded per family rather
    # than inferred: getting it backwards is as bad as omitting it.
    needs_explicit_name: bool = True
    extra_notes: tuple[str, ...] = field(default=())
    # A contract test to render instead of `_PLUGIN_CONTRACT_TEST`, for a family
    # whose contract base needs more than the factory — a function provider's
    # suite also asks for a connection per scenario, and a stub that left that
    # unimplemented would render a suite that fails on day one.
    contract_test: str | None = None


_GUARDRAIL_BODY = '''\
class __CLASS__:
    """A guardrail detector. Runs on inbound and/or outbound text."""

    # `name` is a member of the GuardrailDetector Protocol, and it is also what
    # the registry registers this detector under.
    name: ClassVar[str] = "__NAME__"
    passes: ClassVar[frozenset[Literal["in", "out"]]] = frozenset({"in", "out"})

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with what the detector actually checks.",
        params=[ParamField(name="phrase", label="Banned phrase", type="string", required=True)],
    )

    async def check(self, text: str, ctx: GuardrailContext) -> DetectorVerdict:
        phrase = str(ctx.config.get("phrase") or "")
        if phrase and phrase.lower() in text.lower():
            return DetectorVerdict(action="block", detail=f"contains {phrase!r}")
        return DetectorVerdict(action="allow")
'''

_EVAL_JUDGE_BODY = '''\
class __CLASS__:
    """An eval judge: scores one output against a rubric, 1-5."""

    name: ClassVar[str] = "__NAME__"

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with what the judge measures.",
    )

    async def score(
        self, rubric: str, input: str, output: str, context: dict[str, Any]
    ) -> JudgeScore:
        # Replace with your scoring. A judge that calls a model gets it from the
        # workspace's judge profile, handed in through `context`.
        return JudgeScore(score=5.0, rationale="replace me")
'''

_MEMORY_STORE_BODY = '''\
class __CLASS__:
    """A memory store. Every method is workspace-scoped — never cross it.

    This family declares no `name`: the **entry-point name** is the id it
    resolves under, so do not add one.
    """

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with where the memories are stored.",
    )

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str], list[MemoryRecord]] = {}

    async def write(self, workspace_id: str, record: MemoryRecord) -> None:
        self._rows.setdefault((workspace_id, record.scope, record.scope_key), []).append(record)

    async def recall(
        self,
        workspace_id: str,
        scope: str,
        scope_key: str,
        query_embedding: list[float],
        k: int,
    ) -> list[MemoryRecord]:
        return self._rows.get((workspace_id, scope, scope_key), [])[:k]

    async def erase(self, workspace_id: str, *, scope_key: str | None = None) -> None:
        for key in list(self._rows):
            if key[0] == workspace_id and (scope_key is None or key[2] == scope_key):
                del self._rows[key]
'''

_KNOWLEDGE_SOURCE_BODY = '''\
class __CLASS__:
    """A knowledge source: yields documents for a KB to ingest.

    Two things here are not optional, and both fail *after* boot if you get them
    wrong — see the module docstring in the README.
    """

    kind: ClassVar[str] = "__NAME__"
    # Resolution is `registry.knowledge_sources()[plan.source_kind]`, keyed on
    # `kind` — but the registry registers under `name`. Without this line the
    # source registers under the entry-point name and every lookup misses,
    # silently.
    name: ClassVar[str] = kind

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with where the documents come from.",
        group_label="Bring your own",
        params=[ParamField(name="endpoint", label="Endpoint", type="string", required=True)],
    )

    async def fetch(
        self, config: dict[str, Any], ctx: IngestContext
    ) -> AsyncIterator[SourceDocument]:
        # `fetch` is a coroutine that **returns** an async iterator. Writing it
        # as `async def fetch(...)` with a bare `yield` makes it an async
        # generator, which cannot be awaited — and the caller awaits it. Do the
        # awaits out here, and return an inner generator.
        content_ref = await ctx.put_object(b"replace me", "text/plain")

        async def generate() -> AsyncIterator[SourceDocument]:
            yield SourceDocument(
                uri=str(config.get("endpoint") or "__NAME__://example"),
                mime_type="text/plain",
                content_ref=content_ref,
                metadata={},
            )

        return generate()
'''

_SKILL_SOURCE_BODY = '''\
class __CLASS__:
    """A skill source: returns skill documents for a workspace.

    Everything returned enters `scan_status=pending` quarantine (WS3) — a source
    cannot bypass the scan, and should not try to.
    """

    kind: ClassVar[str] = "__NAME__"
    # Resolution keys on `kind`, registration keys on `name`. Without this line
    # the source registers under the entry-point name and every lookup misses.
    name: ClassVar[str] = kind

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with where the skills come from.",
        group_label="Bring your own",
    )

    async def fetch(self, config: dict[str, Any]) -> list[SkillDocument]:
        return [SkillDocument(name="example", content_md="# Replace me")]
'''

_VECTOR_STORE_BODY = """\
@dataclass
class _Client:
    \"\"\"Stands in for the store's client, so the scaffold runs and passes its
    contract suite with nothing installed: a working in-memory store. Replace
    it with the real client (an `AsyncQdrantClient`, an `AsyncOpenSearch`, ...)
    and each method below with the store's own call.\"\"\"

    chunks: dict[tuple[str, str], list[Chunk]] = field(default_factory=dict)
    #: The width each collection was made at: a store keeps one per collection.
    dims: dict[tuple[str, str], int] = field(default_factory=dict)


async def _close(client: _Client) -> None:
    \"\"\"Close a client the cache let go of. Replace with the client's own close.\"\"\"
    client.chunks.clear()
    client.dims.clear()


def _matches(chunk: Chunk, filters: dict[str, Any] | None) -> bool:
    \"\"\"Metadata containment, as a store's payload filter does it.\"\"\"
    return all(chunk.metadata.get(key) == value for key, value in (filters or {}).items())


def _cosine(left: list[float], right: list[float] | None) -> float:
    if not right:
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=False))
    norm = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    return dot / norm if norm else 0.0


#: One client per connection configuration, shared by every adapter bound to it.
#: `for_connection` runs for every ingest and every search, and a client built
#: there would be a connection pool per call, never closed. The cache keys on a
#: hash of the configuration, so a credential in it is not kept as plain text.
_CLIENTS: ClientCache[_Client] = ClientCache(close=_close)


class __CLASS__(VectorStoreAdapterBase):
    \"\"\"A vector-store adapter, configured per connection.

    Extending `VectorStoreAdapterBase` gives you the python-RRF hybrid fallback
    for free — implement `hybrid_search` yourself only if the store does hybrid
    natively, and then say so in `capabilities`. The fallback also applies the
    per-call `alpha` weighting for you, so a store that does not do native
    hybrid gets the lexical/neural tuning without writing any of it.

    The registered instance is a template: core calls `for_connection` with a
    workspace's saved settings and credential to get one bound to its store.
    `probe` tests settings before they are saved; `health` says whether a saved
    connection answers now.

    This family declares no `name`: the **entry-point name** is the id it
    resolves under, so do not add one.
    \"\"\"

    # Set `fixed_metric=True` if the store binds its distance function when a
    # collection is created and cannot change it in place. Core reads that flag
    # to refuse a metric change on a populated KB, rather than letting the
    # setting drift away from what the store is actually computing.
    capabilities = AdapterCapabilities(
        native_hybrid=False, native_keyword=False, fixed_metric=False
    )

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with the store this adapter talks to.",
        group_label="Bring your own",
        params=[ParamField(name="endpoint", label="Endpoint", type="string", required=True)],
        # `probe` below: the connection form's Test button, and the wizard's
        # check that a model's vectors fit this store.
        supports_probe=True,
    )

    def __init__(self, endpoint: str = "memory://__NAME__", api_key: str = "") -> None:
        self._endpoint = endpoint
        self._api_key = api_key
        self._client_obj: _Client | None = None

    def for_connection(
        self, *, params: dict[str, Any], credential: dict[str, str]
    ) -> "__CLASS__":
        \"\"\"An adapter bound to one connection. A new instance, never this one
        changed: one process serves every workspace, and an adapter that
        reconfigured itself would answer the wrong store for whichever request
        lost the race. Cheap: the client comes from `_CLIENTS`.\"\"\"
        return __CLASS__(
            str(params.get("endpoint") or ""), api_key=credential.get("api_key", "")
        )

    def _client(self) -> _Client:
        if self._client_obj is None:
            self._client_obj = _CLIENTS.lease(
                (self._endpoint, self._api_key), _Client, holder=self
            )
        return self._client_obj

    async def health(self) -> ProviderHealth:
        \"\"\"Whether the store answers now. Replace with a cheap real call.\"\"\"
        reachable = bool(self._endpoint)
        return ProviderHealth(ok=reachable, detail="" if reachable else "no endpoint")

    async def probe(
        self, config: dict[str, Any], *, credential: dict[str, str] | None = None
    ) -> dict[str, Any]:
        \"\"\"Test settings before they are saved (`StoreProbe`). Replace the body
        with: reach the store, check the credential, then create a temporary
        collection, write a point, find it, and delete it again.\"\"\"
        if not str(config.get("endpoint") or ""):
            return StoreProbe(ok=False, detail="An endpoint is required.").model_dump()
        return StoreProbe(
            ok=True,
            detail="Reached the store.",
            reachable=True,
            round_trip=True,
            max_dims=4096,
            metrics=["cosine"],
            keyword="filter",
        ).model_dump()

    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None:
        \"\"\"Create the collection at `dim`, or leave one of that width. One of
        another width is refused, never dropped: that would take every other
        document's vectors with it.\"\"\"
        client, key = self._client(), (workspace_id, kb_id)
        stored = client.dims.get(key)
        if stored is not None and stored != dim:
            raise CollectionWidthError(
                f"{workspace_id}/{kb_id}", stored_dim=stored, requested_dim=dim
            )
        client.dims[key] = dim
        client.chunks.setdefault(key, [])

    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Chunk]) -> None:
        client, key = self._client(), (workspace_id, kb_id)
        by_id = {chunk.id: chunk for chunk in client.chunks.setdefault(key, [])}
        by_id.update({chunk.id: chunk for chunk in chunks})
        client.chunks[key] = list(by_id.values())

    async def delete(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        document_id: str | None = None,
        chunk_ids: list[str] | None = None,
    ) -> None:
        client, key = self._client(), (workspace_id, kb_id)
        if document_id is None and chunk_ids is None:
            client.chunks[key] = []  # purge the KB's chunks; the width stays
            return
        client.chunks[key] = [
            chunk
            for chunk in client.chunks.get(key, [])
            if not (document_id is not None and chunk.document_id == document_id)
            and not (chunk_ids is not None and chunk.id in chunk_ids)
        ]

    async def dense_search(
        self,
        workspace_id: str,
        kb_id: str,
        embedding: list[float],
        k: int,
        filters: dict[str, Any] | None = None,
        *,
        metric: str = "cosine",
    ) -> list[ScoredChunk]:
        # Replace with the store's vector search. Tenant scoping is not
        # optional: the (workspace_id, kb_id) key keeps one tenant out of
        # another. `metric` is "cosine" | "dot" | "l2"; honour what the store
        # supports (declaring `fixed_metric` above if it cannot vary). Whatever
        # the metric, return scores where higher means nearer.
        rows = [
            chunk
            for chunk in self._client().chunks.get((workspace_id, kb_id), [])
            if _matches(chunk, filters)
        ]
        scored = [
            ScoredChunk(chunk=chunk, score=_cosine(embedding, chunk.embedding)) for chunk in rows
        ]
        scored.sort(key=lambda hit: -hit.score)
        return scored[:k]

    async def keyword_search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        k: int,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]:
        # Replace with the store's full-text search. This scores each query
        # word by how rare it is in the collection (IDF), so a question full of
        # common words still ranks the chunk about its subject first.
        rows = [
            chunk
            for chunk in self._client().chunks.get((workspace_id, kb_id), [])
            if _matches(chunk, filters)
        ]
        words = [word for word in query.lower().split() if word]
        bags = [set(chunk.text.lower().replace(":", " ").split()) for chunk in rows]
        total = len(rows) or 1
        weight = {
            word: math.log(1 + total / (1 + sum(word in bag for bag in bags))) for word in words
        }
        scored = [
            ScoredChunk(chunk=chunk, score=sum(weight[word] for word in words if word in bag))
            for chunk, bag in zip(rows, bags, strict=True)
        ]
        hits = [hit for hit in scored if hit.score > 0]
        hits.sort(key=lambda hit: -hit.score)
        return hits[:k]
"""

_VECTOR_STORE_TEST = '''\
"""Conformance for __NAME__.

`VectorStoreAdapterContract` is the SDK's suite for this family: subclass it,
override `make_adapter`, and pytest collects the whole suite. `tamtree plugin
test .` runs exactly this. The adapter is built the way core builds it — the
registered template, then `for_connection` with a connection's settings — so
the suite tests the instance that will actually serve searches.
"""

import uuid
from typing import Any

from tamtree_plugin_sdk import VectorStoreAdapter
from tamtree_plugin_sdk.testing import VectorStoreAdapterContract

from __PKG__ import __CLASS__


class Test__CLASS__(VectorStoreAdapterContract):
    def make_adapter(self) -> VectorStoreAdapter:
        # A fresh store per test: adapters bound to one configuration share
        # one client, which is the point of the cache, and would share data.
        endpoint = f"memory://test-{uuid.uuid4().hex}"
        return __CLASS__().for_connection(params={"endpoint": endpoint}, credential={})


async def test_the_probe_refuses_settings_with_no_endpoint() -> None:
    refused: dict[str, Any] = await __CLASS__().probe({}, credential=None)
    assert refused["ok"] is False
    passed: dict[str, Any] = await __CLASS__().probe({"endpoint": "memory://x"}, credential=None)
    assert passed["ok"] is True


async def test_health_answers() -> None:
    bound = __CLASS__().for_connection(params={"endpoint": "memory://x"}, credential={})
    assert (await bound.health()).ok
'''


_EMBEDDING_PROVIDER_BODY = '''\
class __CLASS__:
    """An in-process embedding provider (D-G7).

    Reach for this family only for embedding that genuinely runs **in this
    process** — a bundled ONNX model, a local runtime. A hosted embedding API is
    a `ModelProfile` over LiteLLM and needs no plugin at all.
    """

    name: ClassVar[str] = "__NAME__"
    # `dim` is a ClassVar because the pgvector partial HNSW indexes are
    # per-width: a provider whose width is not knowable before it runs falls off
    # the index and turns every search into an exact scan.
    dim: ClassVar[int] = 8

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with the model this provider runs.",
    )

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        # Replace with your model. One vector per input, in input order, each
        # exactly `dim` wide — the contract test checks all three.
        return [[float(len(text) % 7)] * self.dim for text in texts]
'''

_RERANKER_BODY = '''\
class __CLASS__:
    """A reranker: reorders candidates for a query.

    The contract is narrow and worth re-reading: the result is a **subset** of
    `candidates`, capped at `top_n`, ordered by non-increasing score. You may
    drop a candidate; you may never invent one, and never return more than asked
    — the caller sizes its context window on `top_n`.
    """

    name: ClassVar[str] = "__NAME__"

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with how the reranking is done.",
    )

    async def rerank(
        self,
        workspace_id: str,
        query: str,
        candidates: list[ScoredChunk],
        *,
        top_n: int,
        profile: dict[str, Any] | None,
    ) -> list[ScoredChunk]:
        ranked = sorted(candidates, key=lambda candidate: candidate.score, reverse=True)
        return ranked[:top_n]
'''

_SEARCH_PROVIDER_BODY = '''\
class __CLASS__:
    """A search provider: answers the built-in `web_search` tool.

    Return at most `k` results, best first, each with an absolute http(s) URL,
    and raise `SearchProviderError` when the search itself failed, so "no
    results" and "search is broken" read differently to the model. Call out
    only through `http`: it applies the workspace's egress policy. The
    workspace's credential of `credential_type` arrives as `credential`.
    """

    name: ClassVar[str] = "__NAME__"
    display_name: ClassVar[str] = "__NAME__"
    credential_type: ClassVar[str] = "api_key"

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with which search service it calls.",
    )

    async def search(
        self,
        query: str,
        k: int,
        *,
        credential: Mapping[str, str],
        http: SafeHttpClient,
    ) -> list[SearchResult]:
        if not credential.get("api_key"):
            raise SearchProviderError("The connection has no API key.")
        results = [SearchResult(title=query, url="https://example.com/", snippet="")]
        return results[:k]
'''

_FUNCTION_PROVIDER_BODY = '''\
class __CLASS__:
    """A function provider: calls functions on one cloud for the Cloud Function node.

    Write one only for a cloud whose auth a plain URL cannot express (a request
    signature, a token exchange). For an HTTP endpoint the built-in `https`
    provider and an `https_function` connection already work, with no plugin.

    The contract is worth re-reading: refuse an oversize body before touching the
    network; a function that ran and failed is a `FunctionReply`, not an
    exception; and every request goes through `conn.http()`. Never build a client
    of your own, or the egress policy no longer applies.
    """

    name: ClassVar[str] = "__NAME__"
    credential_types: ClassVar[tuple[str, ...]] = ("https_function",)

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with the cloud this provider calls.",
    )

    def limits(self) -> ProviderLimits:
        return ProviderLimits(
            sync_max_s=300,
            request_max_bytes=6 * 1024 * 1024,
            reply_max_bytes=6 * 1024 * 1024,
            wait_modes=frozenset({"result", "callback", "polling", "nothing"}),
        )

    async def list_functions(
        self, conn: FunctionConnection, *, region: str | None, cursor: str | None
    ) -> FunctionPage:
        response = await conn.http().get(
            f"{conn.fields['url']}/functions", params={"cursor": cursor} if cursor else None
        )
        _raise_for_status(response.status_code, "The function list")
        data = response.json()
        return FunctionPage(
            functions=[
                FunctionSummary(ref=FunctionRef(name=entry["name"]), label=entry["name"])
                for entry in data["functions"]
            ],
            next_cursor=data.get("next_cursor"),
        )

    async def describe(self, conn: FunctionConnection, ref: FunctionRef) -> FunctionSummary:
        return FunctionSummary(ref=ref, label=ref.name)

    async def invoke(
        self, conn: FunctionConnection, ref: FunctionRef, call: Invocation
    ) -> FunctionReply | Accepted | PollHandle:
        limit = self.limits().request_max_bytes
        if len(call.body) > limit:
            raise FunctionRequestTooLarge(
                f"The request to {ref.name} is {len(call.body)} bytes; the limit is {limit}.",
                limit=limit,
            )
        response = await conn.http().post(
            f"{conn.fields['url']}/functions/{ref.name}/invoke",
            content=call.body,
            headers={"content-type": call.content_type, "idempotency-key": call.idempotency_key},
            timeout=call.timeout_s,
        )
        _raise_for_status(response.status_code, ref.name)
        if response.status_code == 202:
            location = response.headers.get("location")
            return PollHandle(status_url=location) if location else Accepted()
        if response.status_code >= 500:
            return FunctionReply(
                status="function_error",
                body=response.content,
                function_error=response.text[:500] or f"{ref.name} failed",
            )
        return FunctionReply(
            status="ok", body=response.content, content_type=response.headers.get("content-type")
        )

    async def poll(self, conn: FunctionConnection, handle: PollHandle) -> PollStatus:
        response = await conn.http().get(handle.status_url)
        _raise_for_status(response.status_code, "The job status")
        if response.status_code == 202:
            return PollStatus(done=False)
        return PollStatus(done=True, reply=FunctionReply(status="ok", body=response.content))


def _raise_for_status(status: int, what: str) -> None:
    """Map the far side's refusals to the errors the node knows how to explain."""
    if status == 429:
        raise FunctionThrottled(f"{what} was rate limited.")
    if status in (401, 403):
        raise FunctionTrustError(
            f"{what} was refused.",
            missing="replace this with the permission or trust condition to add",
        )
    if status == 404:
        raise FunctionNotFound(f"{what} was not found.")
'''

_CREDENTIAL_PROVIDER_BODY = '''\
class __CLASS__:
    """A credential provider: where this instance's secrets actually live.

    Replaces the default envelope-encryption provider with Vault, External
    Secrets, or whatever your org runs. The `secrets` permission is **required**
    — the registry refuses a credential provider without it.

    This family declares no `name`: the **entry-point name** is the id it
    resolves under, so do not add one.
    """

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with the secret store this talks to.",
    )

    def __init__(self) -> None:
        self._store: dict[tuple[str, str], dict[str, str]] = {}

    async def get(
        self, workspace_id: str, credential_id: str, *, run_id: str | None = None
    ) -> dict[str, str]:
        # A missing credential is a KeyError, by contract — never an empty dict,
        # which a caller would happily send as an empty Authorization header.
        return self._store[(workspace_id, credential_id)]

    async def put(self, workspace_id: str, credential_id: str, data: dict[str, str]) -> None:
        self._store[(workspace_id, credential_id)] = dict(data)

    async def delete(self, workspace_id: str, credential_id: str) -> None:
        self._store.pop((workspace_id, credential_id), None)
'''

_TOOL_BODY = '''\
class __CLASS__:
    """A tool runtime.

    Note one honest asymmetry: `tamtree.tools` is the only live family with **no
    boot-time `isinstance` check** — it is absent from the registry's protocol
    table, so a runtime that does not satisfy `ToolRuntime` registers happily and
    fails when something calls it. The contract test below is what catches that,
    so keep it.

    This family declares no `name`: the **entry-point name** is the id it
    resolves under, so do not add one.
    """

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with what the runtime executes.",
    )

    def __init__(self) -> None:
        # A real runtime uses the platform's idempotency store; an in-memory dict
        # is enough to show the shape the contract requires.
        self._seen: dict[tuple[str, str], ToolResult] = {}

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        # Two obligations that are easy to miss and are contract-tested. A
        # side-effecting tool with no key must be **refused**, not run — the
        # runtime has no way to make a retry safe, and running it anyway is how a
        # replay charges a customer twice.
        if tool.side_effecting and idempotency_key is None:
            raise ValueError(f"tool {tool.id!r} is side-effecting and needs an idempotency key")
        if idempotency_key is not None:
            cached = self._seen.get((workspace_id, idempotency_key))
            if cached is not None:
                # A replay returns the *original* output, flagged — never a fresh
                # execution that happens to look the same.
                return cached.model_copy(update={"deduplicated": True})

        result = ToolResult(ok=True, output=dict(input), error=None, duration_ms=0)
        if idempotency_key is not None:
            self._seen[(workspace_id, idempotency_key)] = result
        return result
'''

_NODE_BODY = '''\
class __CLASS__:
    """A node: one step on the canvas.

    Unlike every other family, a node's `manifest` is a **`NodeManifest`**, not
    an `ExtensionManifest` — the palette, the inspector and the compiler all read
    it. The registry narrows on type when it reads an extension manifest, so
    declaring both under one attribute is not possible and not needed.
    """

    # Resolution is `registry.nodes().get(node.type)`, keyed on `manifest.name`,
    # while registration keys on `name`. Without this line the node registers
    # under the entry-point name and no flow can reference it.
    name: ClassVar[str] = "__NAME__"

    manifest: ClassVar[NodeManifest] = NodeManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with what the node does.",
        category="Custom",
        kind="action",
        inputs=[PortSpec(name="main")],
        outputs=[PortSpec(name="main")],
        params=[ParamField(name="message", label="Message", type="string")],
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        # One output item per input item, which is the §6.6 default. A node with
        # no inputs (a trigger) emits a single item instead.
        message = str(ctx.param("message") or "")
        incoming = ctx.input_items() or [Item()]
        return {"main": [Item(json={"message": message}) for _ in incoming]}
'''

_CREDENTIAL_TYPE_BODY = """\
# `tamtree.credential_types` is the one family that carries **data, not an
# implementation**: the entry point yields a `CredentialTypeSpec`, there is no
# Protocol to satisfy, and no contract-test base exists. The registered name must
# equal `spec.type` or the boot refuses it — the credential form would otherwise
# be unresolvable.
#
# A duplicate type name is an **error at boot**, naming both contributors, rather
# than last-write-wins: a silently shadowed type would put a user's secret in a
# differently-shaped record than the form they filled in.
__CLASS__ = CredentialTypeSpec(
    type="__NAME__",
    display_name="__NAME__",
    description="Replace this with what the credential is for.",
    auth_kind="api_key",
    fields=[
        CredentialFieldSpec(name="api_key", label="API key", secret=True, required=True),
    ],
)
"""

_TELEMETRY_EXPORTER_BODY = '''\
class __CLASS__:
    """A span exporter: where this deployment's traces go (OB-D3).

    Most platforms need no plugin at all — Langfuse, Grafana Tempo, Jaeger,
    Datadog and Phoenix all ingest OTLP, which core ships as
    `OTEL_TRACES_EXPORTER=otlp`. Write one of these only for a wire format OTLP
    cannot express, or for an in-process collector.
    """

    name: ClassVar[str] = "__NAME__"

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with where the spans go.",
    )

    def build(self, settings: Mapping[str, Any]) -> Any:
        # Called once at process boot with the operator's environment. Return an
        # OpenTelemetry `SpanExporter`.
        #
        # Do NOT dial the collector here: boot is not the place to discover a
        # wrong endpoint, and a raising `build` would turn a typo into a failed
        # start rather than a disabled trace pipeline.
        from opentelemetry.sdk.trace.export import ConsoleSpanExporter

        return ConsoleSpanExporter()
'''

_DOCUMENT_PARSER_BODY = '''\
class __CLASS__:
    """A document parser: bytes in, structural blocks out.

    Keep what the format knows: headings (`headings_path`), pages, boxes and
    block kinds are what make a citation open the right place. This stub
    splits plain text on blank lines; `DocumentParserContract` keeps you honest.
    """

    name: ClassVar[str] = "__NAME__"
    mime_types: ClassVar[tuple[str, ...]] = ("text/plain",)

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with the formats it reads.",
    )

    async def parse(
        self, data: bytes, mime_type: str, filename: str, ctx: PipelineContext
    ) -> list[Block]:
        text = data.decode("utf-8", errors="replace")
        return [
            Block(text=part.strip(), kind="paragraph")
            for part in text.split("\\n\\n")
            if part.strip()
        ]
'''

_CHUNKER_BODY = '''\
class __CLASS__:
    """A chunker: blocks in, chunk drafts out.

    `config.target_tokens` is the size the KB asked for; `config.params` are
    the parameters your manifest declares. This stub packs each block's words
    into pieces of that many words; `ChunkerContract` keeps you honest.
    """

    name: ClassVar[str] = "__NAME__"

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with how it splits documents.",
    )

    async def chunk(self, blocks: list[Block], config: ChunkerConfig) -> list[ChunkDraft]:
        size = max(config.target_tokens, 1)
        drafts: list[ChunkDraft] = []
        for block in blocks:
            words = block.text.split()
            for start in range(0, len(words), size):
                drafts.append(ChunkDraft(text=" ".join(words[start : start + size])))
        return drafts
'''

_CHUNK_ENRICHER_BODY = '''\
class __CLASS__:
    """A chunk enricher: chunk drafts in, chunk drafts out.

    Change `embed_text` to steer what is embedded without changing what is
    shown; add metadata; add synthetic chunks with `is_synthetic=True`. Never
    drop or reorder the chunks you were given. This stub prefixes the document
    title for embedding (contextual retrieval in miniature).
    """

    name: ClassVar[str] = "__NAME__"

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with what it adds to each chunk.",
    )

    async def enrich(
        self,
        doc: DocumentInfo,
        chunks: list[ChunkDraft],
        ctx: PipelineContext,
        params: dict[str, Any],
    ) -> list[ChunkDraft]:
        prefix = f"From {doc.title or doc.uri}: "
        return [
            ChunkDraft(
                text=chunk.text,
                embed_text=prefix + chunk.text,
                embedding=chunk.embedding,
                metadata=dict(chunk.metadata),
                is_synthetic=chunk.is_synthetic,
            )
            for chunk in chunks
        ]
'''

_QUERY_TRANSFORM_BODY = '''\
class __CLASS__:
    """A query transform: a question in, the queries to run out.

    Keep the user's own question (`kind="original"`) unless you have a reason
    not to; the engine searches every variant and fuses the results. This stub
    adds the previous turn as context when there is one.
    """

    name: ClassVar[str] = "__NAME__"

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with how it rewrites questions.",
    )

    async def transform(
        self,
        query: str,
        history: list[ConversationTurn],
        ctx: PipelineContext,
        params: dict[str, Any],
    ) -> list[QueryVariant]:
        variants = [QueryVariant(text=query, kind="original")]
        if history:
            variants.append(
                QueryVariant(text=f"{history[-1].text} {query}", kind="rewrite", weight=0.5)
            )
        return variants
'''

_KNOWLEDGE_PROVIDER_BODY = """\
class __CLASS__:
    \"\"\"A knowledge provider: a knowledge base whose storage and retrieval you own.

    Write one for a service that keeps the documents itself (a managed RAG
    service, a graph store, a search engine). A plain vector database is a
    `vector_stores` adapter instead: Tamtree then does the chunking and
    embedding, and the store holds the vectors.

    This stub keeps one chunk per document in a dict so the contract suite
    passes on day one. Replace `search` with a call to your service through
    `host.http()`, and delete `ingest` and `delete` if your service fills
    itself (set `capabilities.ingest` to match). `KnowledgeProviderContract`
    keeps you honest, and its isolation test is the one never to weaken.
    \"\"\"

    name: ClassVar[str] = "__NAME__"

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with where the knowledge lives.",
    )

    def __init__(self) -> None:
        self.capabilities = ProviderCapabilities(ingest=True)
        self._docs: dict[tuple[str, str], dict[str, str]] = {}

    async def search(self, request: RetrievalRequest) -> RetrievalPayload:
        # Every read is scoped by (workspace_id, kb_id): never search wider.
        docs = self._docs.get((request.workspace_id, request.kb_id), {})
        wanted = set(request.query.lower().split())
        hits = sorted(
            (
                (len(wanted & set(text.lower().split())), doc_id, text)
                for doc_id, text in docs.items()
            ),
            reverse=True,
        )
        chunks = [
            RetrievedChunk(
                id=f"{doc_id}:0",
                document_id=doc_id,
                document_title=doc_id,
                ord=0,
                text=text,
                score=float(score),
            )
            for score, doc_id, text in hits[: request.k]
            if score > 0
        ]
        return RetrievalPayload(
            chunks=chunks,
            chunk_ids=[chunk.id for chunk in chunks],
            used=RetrievalUsed(mode="provider", k=request.k, alpha=None),
        )

    async def ingest(
        self, workspace_id: str, kb_id: str, docs: list[IngestDocument]
    ) -> list[IngestOutcome]:
        store = self._docs.setdefault((workspace_id, kb_id), {})
        for doc in docs:
            store[doc.document_id] = doc.content.decode("utf-8", errors="replace")
        return [IngestOutcome(document_id=doc.document_id, chunk_count=1) for doc in docs]

    async def delete(self, workspace_id: str, kb_id: str, doc_ids: list[str]) -> None:
        store = self._docs.get((workspace_id, kb_id), {})
        for doc_id in doc_ids:
            store.pop(doc_id, None)
"""

_RECORD_SOURCE_BODY = """\
class __CLASS__:
    \"\"\"A record source: where the Records nodes read and take work from.

    The nodes own the filter language, claiming a record so two runs never take
    it, and finding "the record this run took" again. You own only how rows are
    read and written. This stub keeps its rows in a dict so the contract suite
    passes on day one; replace each method's body with calls to your vendor's
    API through `ctx.http()`, and `RecordSourceContract` keeps you honest.
    \"\"\"

    name: ClassVar[str] = "__NAME__"
    # The connection types a step may bind for this source; empty means none.
    credential_types: ClassVar[tuple[str, ...]] = ()

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with where the records live.",
    )

    def __init__(self) -> None:
        self._tables: dict[str, list[tuple[dict[str, Any], RecordMarker]]] = {}
        self._ids = 0

    def _record(self, location: Mapping[str, Any], index: int, key_column: str | None) -> Record:
        fields, marker = self._tables[str(location.get("table"))][index]
        key = fields.get(key_column) if key_column else None
        return Record(
            ref=RecordRef(
                source=self.name,
                location=dict(location),
                id=str(key) if key is not None else marker.id,
                key_column=key_column if key is not None else None,
                hint=index + 1,
            ),
            fields=dict(fields),
            marker=marker,
        )

    async def schema(self, ctx: ExecutionContext, location: Mapping[str, Any]) -> RecordSchema:
        names: dict[str, None] = {}
        for fields, _ in self._tables.get(str(location.get("table")), []):
            names.update(dict.fromkeys(fields))
        return RecordSchema(
            columns=[RecordColumn(name=name) for name in names], fingerprint="|".join(names)
        )

    async def find(
        self,
        ctx: ExecutionContext,
        location: Mapping[str, Any],
        query: RecordQuery,
        *,
        key_column: str | None = None,
    ) -> list[Record]:
        rows = self._tables.get(str(location.get("table")), [])
        records = [self._record(location, index, key_column) for index in range(len(rows))]
        # The one filter every source applies; push it down to your API when
        # it can filter, and keep this for what it cannot.
        return apply_query(records, query)

    async def update(
        self,
        ctx: ExecutionContext,
        ref: RecordRef,
        fields: Mapping[str, Any],
        *,
        expect: Mapping[str, Any] | None = None,
        marker: RecordMarker | None = None,
    ) -> Record:
        rows = self._tables.get(str(ref.location.get("table")), [])
        for index, (row, held) in enumerate(rows):
            if ref.key_column and str(row.get(ref.key_column)) != ref.id:
                continue
            if not ref.key_column and held.id != ref.id:
                continue
            for column, value in (expect or {}).items():
                if not matches(row, RecordFilter(column=column, value=value)):
                    raise RecordConflict(f"{column!r} changed since it was read")
            row.update(fields)
            if marker is not None:
                rows[index] = (row, marker.model_copy(update={"id": marker.id or held.id}))
            return self._record(ref.location, index, ref.key_column)
        raise RecordNotFound(f"no record {ref.id!r}")

    async def append(
        self,
        ctx: ExecutionContext,
        location: Mapping[str, Any],
        fields: Mapping[str, Any],
        *,
        key_column: str | None = None,
    ) -> Record:
        self._ids += 1
        rows = self._tables.setdefault(str(location.get("table")), [])
        rows.append((dict(fields), RecordMarker(id=f"r{self._ids}")))
        return self._record(location, len(rows) - 1, key_column)
"""

_CREDENTIAL_SETUP_BODY = '''\
class __CLASS__:
    """A credential setup provider: what a credential type's setup step shows
    when it has to be computed (§7 credential setup).

    The steps themselves are data on your `CredentialTypeSpec.setup`; a step
    names this provider with `provider="__NAME__"`. You are handed the
    credential's non-secret fields only — everything you return is shown in a
    browser — and you return blocks, never HTML.
    """

    name: ClassVar[str] = "__NAME__"
    # The credential types whose steps may name this provider. A step of any
    # other type naming it is refused at boot.
    credential_types: ClassVar[tuple[str, ...]] = ("__NAME__",)

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="__NAME__",
        display_name="__NAME__",
        description="Replace this with what the setup guides the user through.",
    )

    async def render(
        self, ctx: SetupContext, step_id: str, choice: str | None
    ) -> list[SetupBlock]:
        # Runs on every view of the step: keep it cheap and side-effect free.
        # A step you do not know renders as nothing, never an error.
        if step_id != "connect":
            return []
        return [
            TextBlock(body="Create an API key in the vendor's console, then paste it below."),
            LinkBlock(label="Open the console", url="https://vendor.example/keys"),
            ValueBlock(label="This credential's id", value=ctx.credential_id),
        ]
'''

_CREDENTIAL_SETUP_TEST = '''\
"""Conformance for __NAME__.

`CredentialSetupProviderContract` is the SDK's contract suite for this family.
Besides the factory it asks for a context — the credential's non-secret fields,
as the host would hand them over — and the `(step_id, choice)` pairs you serve;
every pair is rendered and checked. `tamtree plugin test .` runs exactly this.
"""

from tamtree_plugin_sdk import CredentialSetupProvider, SetupContext
from tamtree_plugin_sdk.testing import CredentialSetupProviderContract, FakeSetupContext

from __PKG__ import __CLASS__


class Test__CLASS__(CredentialSetupProviderContract):
    def make_provider(self) -> CredentialSetupProvider:
        return __CLASS__()

    def make_context(self) -> SetupContext:
        return FakeSetupContext(credential_type="__NAME__")

    def steps(self) -> list[tuple[str, str | None]]:
        return [("connect", None)]
'''

_CURATED_BACKEND_BODY = '''\
class __CLASS__:
    """A curated tool backend: one binary, a fixed vocabulary of operations.

    The platform runs it — isolation, the hosted-profile gate, input
    materialization and the resource ceilings all live in the host's curated
    runtime. This class contributes only three things: where the binary is,
    what operations exist, and what each one's argv is.

    The security rule the family exists to enforce: a preset's `params_model`
    validates every knob to a bounded numeric/enum value, and `compile` then
    builds a **fixed argv list** from typed values. Never a shell string, never
    a caller's text interpolated into an argument.

    Note the plain annotations rather than `ClassVar`: `CuratedBackend` declares
    instance attributes, and mypy --strict refuses a class variable in their
    place.
    """

    #: Must match the name this plugin registers under — it is what a
    #: `ToolSpec.entrypoint` names, and the host refuses a backend whose `id`
    #: disagrees rather than leaving the tool unreachable under one spelling.
    id: str = "__NAME__"

    #: This tool's own ceilings (decision E). A node may ask for less, never more.
    limits: MediaLimits = MediaLimits(
        fsize_bytes=512 * 1024 * 1024,
        timeout_s=300,
        memory_mb=1024,
    )

    def __init__(self) -> None:
        self.presets: Mapping[str, Preset] = {"render": _RenderPreset()}

    def resolve_binary(self) -> str:
        # Raise if it is absent — the host reports the tool as unavailable on
        # this worker rather than failing the render with a confusing error.
        path = shutil.which("__NAME__")
        if path is None:
            raise RuntimeError("__NAME__ is not installed on this worker")
        return path


class _RenderParams(BaseModel):
    """Every knob, bounded. `extra="forbid"` is what makes an unknown key a
    refusal instead of something that reaches argv."""

    model_config = ConfigDict(extra="forbid")

    width: int = Field(default=1080, ge=16, le=4096)
    height: int = Field(default=1920, ge=16, le=4096)


class _RenderPreset:
    name: str = "render"
    params_model: type[BaseModel] = _RenderParams

    def compile(
        self, *, binary: str, inputs: Sequence[str], params: BaseModel
    ) -> CompiledCommand:
        assert isinstance(params, _RenderParams)
        if not inputs:
            raise CuratedCompileError("render needs at least one input")
        # Pure: no I/O, no clock, no temp paths — two compiles of the same
        # params must produce the same argv, or the render is not reproducible.
        return CompiledCommand(
            argv=[
                binary,
                "--size",
                f"{params.width}x{params.height}",
                *inputs,
                "output.mp4",
            ],
            output=PresetOutput(attachment="media", rel_path="output.mp4", mime="video/mp4"),
        )
'''


_FUNCTION_PROVIDER_TEST = '''\
"""Conformance for __NAME__.

`FunctionProviderContract` is the SDK's contract suite for this family. Besides
the factory it asks for a connection per *scenario*: what the far side answers
(a success, a function error, a throttle, a trust failure, and so on). Each
scenario below is a recorded exchange; replace them with what your cloud really
says. `tamtree plugin test .` runs exactly this.
"""

import httpx
from tamtree_plugin_sdk import FunctionConnection, FunctionProvider
from tamtree_plugin_sdk.testing import (
    FakeFunctionConnection,
    FunctionProviderContract,
    FunctionScenario,
    RecordingTransport,
)

from __PKG__ import __CLASS__

BASE = "https://functions.example.com"


def _responses(scenario: FunctionScenario) -> list[httpx.Response]:
    """Fresh responses per call: a transport hands each one out exactly once."""
    ok = httpx.Response(200, json={"items": [{"json": {"echo": True}}]})
    return {
        "list": [
            httpx.Response(200, json={"functions": [{"name": "a"}], "next_cursor": "p2"}),
            httpx.Response(200, json={"functions": [{"name": "b"}]}),
        ],
        "ok": [ok],
        "function_error": [httpx.Response(500, text="Traceback: boom")],
        "throttled": [httpx.Response(429)],
        "untrusted": [httpx.Response(403)],
        "accepted": [httpx.Response(202)],
        "poll": [
            httpx.Response(202, headers={"location": f"{BASE}/status/1"}),
            httpx.Response(202),
            ok,
        ],
    }[scenario]


class Test__CLASS__(FunctionProviderContract):
    def make_provider(self) -> FunctionProvider:
        return __CLASS__()

    def make_connection(self, scenario: FunctionScenario) -> FunctionConnection:
        return FakeFunctionConnection(
            transport=RecordingTransport(_responses(scenario)), fields={"url": BASE}
        )
'''


_TABLE: dict[str, _Family] = {
    GROUP_GUARDRAILS: _Family(
        protocol="GuardrailDetector",
        contract="GuardrailDetectorContract",
        factory="make_detector",
        body=_GUARDRAIL_BODY,
        imports=("DetectorVerdict", "ExtensionManifest", "GuardrailContext", "ParamField"),
    ),
    GROUP_EVAL_JUDGES: _Family(
        protocol="EvalJudge",
        contract="EvalJudgeContract",
        factory="make_judge",
        body=_EVAL_JUDGE_BODY,
        imports=("ExtensionManifest", "JudgeScore"),
    ),
    GROUP_TELEMETRY_EXPORTERS: _Family(
        protocol="TelemetryExporter",
        contract="TelemetryExporterContract",
        factory="make_exporter",
        body=_TELEMETRY_EXPORTER_BODY,
        imports=("ExtensionManifest",),
    ),
    GROUP_FUNCTION_PROVIDERS: _Family(
        protocol="FunctionProvider",
        contract="FunctionProviderContract",
        factory="make_provider",
        body=_FUNCTION_PROVIDER_BODY,
        imports=(
            "Accepted",
            "ExtensionManifest",
            "FunctionConnection",
            "FunctionNotFound",
            "FunctionPage",
            "FunctionRef",
            "FunctionReply",
            "FunctionRequestTooLarge",
            "FunctionSummary",
            "FunctionThrottled",
            "FunctionTrustError",
            "Invocation",
            "PollHandle",
            "PollStatus",
            "ProviderLimits",
        ),
        contract_test=_FUNCTION_PROVIDER_TEST,
    ),
    GROUP_DOCUMENT_PARSERS: _Family(
        protocol="DocumentParser",
        contract="DocumentParserContract",
        factory="make_parser",
        body=_DOCUMENT_PARSER_BODY,
        imports=("Block", "ExtensionManifest", "PipelineContext"),
    ),
    GROUP_CHUNKERS: _Family(
        protocol="Chunker",
        contract="ChunkerContract",
        factory="make_chunker",
        body=_CHUNKER_BODY,
        imports=("Block", "ChunkDraft", "ChunkerConfig", "ExtensionManifest"),
    ),
    GROUP_CHUNK_ENRICHERS: _Family(
        protocol="ChunkEnricher",
        contract="ChunkEnricherContract",
        factory="make_enricher",
        body=_CHUNK_ENRICHER_BODY,
        imports=("ChunkDraft", "DocumentInfo", "ExtensionManifest", "PipelineContext"),
    ),
    GROUP_QUERY_TRANSFORMS: _Family(
        protocol="QueryTransform",
        contract="QueryTransformContract",
        factory="make_transform",
        body=_QUERY_TRANSFORM_BODY,
        imports=("ConversationTurn", "ExtensionManifest", "PipelineContext", "QueryVariant"),
    ),
    GROUP_KNOWLEDGE_PROVIDERS: _Family(
        protocol="KnowledgeProvider",
        contract="KnowledgeProviderContract",
        factory="make_provider",
        body=_KNOWLEDGE_PROVIDER_BODY,
        imports=(
            "ExtensionManifest",
            "IngestDocument",
            "IngestOutcome",
            "ProviderCapabilities",
            "RetrievalPayload",
            "RetrievalRequest",
            "RetrievalUsed",
            "RetrievedChunk",
        ),
    ),
    GROUP_RECORD_SOURCES: _Family(
        protocol="RecordSource",
        contract="RecordSourceContract",
        factory="make_source",
        body=_RECORD_SOURCE_BODY,
        imports=(
            "ExecutionContext",
            "ExtensionManifest",
            "Record",
            "RecordColumn",
            "RecordConflict",
            "RecordFilter",
            "RecordMarker",
            "RecordNotFound",
            "RecordQuery",
            "RecordRef",
            "RecordSchema",
            "apply_query",
            "matches",
        ),
    ),
    GROUP_SEARCH_PROVIDERS: _Family(
        protocol="SearchProvider",
        contract="SearchProviderContract",
        factory="make_provider",
        body=_SEARCH_PROVIDER_BODY,
        imports=(
            "ExtensionManifest",
            "SafeHttpClient",
            "SearchProviderError",
            "SearchResult",
        ),
        permissions=("network",),
    ),
    GROUP_CREDENTIAL_SETUP: _Family(
        protocol="CredentialSetupProvider",
        contract="CredentialSetupProviderContract",
        factory="make_provider",
        body=_CREDENTIAL_SETUP_BODY,
        imports=(
            "ExtensionManifest",
            "LinkBlock",
            "SetupBlock",
            "SetupContext",
            "TextBlock",
            "ValueBlock",
        ),
        contract_test=_CREDENTIAL_SETUP_TEST,
    ),
    GROUP_MEMORY_STORES: _Family(
        protocol="MemoryStore",
        contract="MemoryStoreContract",
        factory="make_store",
        body=_MEMORY_STORE_BODY,
        imports=("ExtensionManifest", "MemoryRecord"),
        needs_explicit_name=False,
    ),
    GROUP_KNOWLEDGE_SOURCES: _Family(
        protocol="KnowledgeSource",
        contract="KnowledgeSourceContract",
        factory="make_source",
        body=_KNOWLEDGE_SOURCE_BODY,
        imports=("ExtensionManifest", "IngestContext", "ParamField", "SourceDocument"),
    ),
    GROUP_SKILL_SOURCES: _Family(
        protocol="SkillSource",
        contract="SkillSourceContract",
        factory="make_source",
        body=_SKILL_SOURCE_BODY,
        imports=("ExtensionManifest", "SkillDocument"),
    ),
    GROUP_VECTOR_STORES: _Family(
        protocol="VectorStoreAdapter",
        contract="VectorStoreAdapterContract",
        factory="make_adapter",
        body=_VECTOR_STORE_BODY,
        imports=(
            "AdapterCapabilities",
            "Chunk",
            "ClientCache",
            "CollectionWidthError",
            "ExtensionManifest",
            "ParamField",
            "ProviderHealth",
            "ScoredChunk",
            "StoreProbe",
            "VectorStoreAdapterBase",
        ),
        contract_test=_VECTOR_STORE_TEST,
        needs_explicit_name=False,
    ),
    GROUP_EMBEDDING_PROVIDERS: _Family(
        protocol="EmbeddingProvider",
        contract="EmbeddingProviderContract",
        factory="make_provider",
        body=_EMBEDDING_PROVIDER_BODY,
        imports=("ExtensionManifest",),
    ),
    GROUP_RERANKERS: _Family(
        protocol="Reranker",
        contract="RerankerContract",
        factory="make_reranker",
        body=_RERANKER_BODY,
        imports=("ExtensionManifest", "ScoredChunk"),
    ),
    GROUP_CREDENTIAL_PROVIDERS: _Family(
        protocol="CredentialProvider",
        contract="CredentialProviderContract",
        factory="make_provider",
        body=_CREDENTIAL_PROVIDER_BODY,
        imports=("ExtensionManifest",),
        permissions=("secrets",),
        needs_explicit_name=False,
    ),
    GROUP_TOOLS: _Family(
        protocol="ToolRuntime",
        contract="ToolRuntimeContract",
        factory="make_runtime",
        body=_TOOL_BODY,
        imports=(
            "BinaryPutter",
            "ExtensionManifest",
            "ToolLimits",
            "ToolResult",
            "ToolSpec",
        ),
        needs_explicit_name=False,
    ),
    GROUP_NODES: _Family(
        protocol="Node",
        contract="NodeContract",
        factory="make_node",
        body=_NODE_BODY,
        imports=(
            "ExecutionContext",
            "Item",
            "NodeManifest",
            "ParamField",
            "PortSpec",
        ),
    ),
    GROUP_CURATED_BACKENDS: _Family(
        protocol="CuratedBackend",
        contract="CuratedBackendContract",
        factory="make_backend",
        body=_CURATED_BACKEND_BODY,
        imports=(
            "CompiledCommand",
            "CuratedCompileError",
            "MediaLimits",
            "Preset",
            "PresetOutput",
        ),
        dependencies=("pydantic",),
        extra_notes=(
            "The host runs this backend inside its own sandbox — the plugin "
            "never starts a process. Keep `compile` pure and `resolve_binary` "
            "the only method that touches the filesystem.",
        ),
    ),
    GROUP_CREDENTIAL_TYPES: _Family(
        protocol="CredentialTypeSpec",
        contract="",  # data, not an implementation — no contract base exists
        factory="",
        body=_CREDENTIAL_TYPE_BODY,
        imports=("CredentialFieldSpec", "CredentialTypeSpec"),
        needs_explicit_name=False,
    ),
}


# -- the code tier -------------------------------------------------------------


def render_plugin_scaffold(
    name: str,
    *,
    family: str,
    body: str | None = None,
    imports: tuple[str, ...] | None = None,
    extra_dependencies: tuple[str, ...] = (),
) -> dict[str, str]:
    """Return {relative path: file content} for a code-tier plugin distribution.

    `name` is the distribution name (`acme-tickets`); the extension registers
    under the same string, so one name is all an author has to choose.

    `body`, `imports` and `extra_dependencies` exist for `tamtree extension eject` (H7),
    which renders **these** templates pre-filled from a declarative spec rather
    than shipping its own. That is the whole reason eject is safe to add: the two
    traps this module encodes (the coroutine-returning-iterator shape, the
    explicit `name`/`kind`) apply to ejected output automatically, and cannot
    drift, because there is one set of templates. If a future pre-fill needs
    something these parameters cannot express, widen them — do not fork.
    """
    group = family_group(family)
    _require_tier(family, group, "code")
    validate_name(name)
    if name.startswith("test"):
        # Guarded here because the render is otherwise valid and the failure —
        # pytest collecting the plugin module as a test module — is baffling.
        raise ScaffoldError(f"{name!r} must not start with 'test' — pytest would collect it")
    pkg = slug_to_package(name)
    spec = _TABLE[group]
    if body is not None:
        # `replace` rather than a second table, so the trap machinery, the
        # contract-test subclass and the manifest all keep applying. The stdlib
        # imports are still *derived* from the body (`_plugin_module`); only the
        # `tamtree_plugin_sdk` names have to be stated, because a pre-filled body
        # uses a different set from the stub it replaces.
        spec = replace(spec, body=body, imports=imports if imports is not None else spec.imports)
    cls = "".join(part.capitalize() for part in pkg.split("_"))

    def fill(template: str) -> str:
        return (
            template.replace("__CLASS__", cls)
            .replace("__PKG__", pkg)
            .replace("__FAMILY__", family)
            .replace("__GROUP__", group)
            .replace("__KIND__", KIND_BY_GROUP[group])
            .replace("__PROTOCOL__", spec.protocol)
            .replace("__CONTRACT__", spec.contract)
            .replace("__FACTORY__", spec.factory)
            # Derived from the same helper the manifest validator uses, so the
            # commented example a scaffold hands out is one that would validate.
            .replace("__SETTINGS_PREFIX__", plugin_settings_prefix(name))
            .replace("__NAME__", name)
        )

    files = {
        "pyproject.toml": fill(_PLUGIN_PYPROJECT)
        .replace("__PERMISSIONS__", _toml_list(spec.permissions))
        .replace(
            "__DEPENDENCIES__",
            _toml_list(("tamtree-plugin-sdk", *spec.dependencies, *extra_dependencies)),
        ),
        "README.md": fill(_PLUGIN_README),
        ".gitignore": ".venv/\n__pycache__/\ndist/\n*.egg-info/\n",
        f"{pkg}/__init__.py": fill(_plugin_module(spec)),
        f"{pkg}/py.typed": "",
        f"{pkg}/tamtree-plugin.toml": fill(_PLUGIN_MANIFEST).replace(
            "__PERMISSIONS__", _toml_list(spec.permissions)
        ),
        "tests/__init__.py": "",
    }
    if spec.contract:
        files["tests/test_contract.py"] = fill(spec.contract_test or _PLUGIN_CONTRACT_TEST)
    else:
        files["tests/test_spec.py"] = fill(_CREDENTIAL_TYPE_TEST)
    return files


def _toml_list(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(f'"{value}"' for value in values) + "]"


def _plugin_module(spec: _Family) -> str:
    """Assemble the stub module, imports derived from the body it will carry.

    Derived rather than declared per family so the two cannot drift: an unused
    import is a ruff error in the author's own repo on day one, and the whole
    point of a scaffold is that it is green when it lands.
    """
    body = spec.body
    # Derived from the body, not from `spec.contract`: a family whose Protocol
    # declares plain instance attributes cannot use `ClassVar` at all (mypy
    # --strict refuses "expected instance variable, got class variable"), so
    # tying the import to the contract base would render an unused import for it.
    typing_names = ["ClassVar"] if "ClassVar[" in body else []
    if "Literal[" in body:
        typing_names.append("Literal")
    if "Any" in body:
        typing_names.append("Any")
    if "cast(" in body:
        typing_names.append("cast")
    abc_names = [
        name
        for name, marker in (
            ("AsyncIterator", "AsyncIterator"),
            ("Mapping", "Mapping["),
            ("Sequence", "Sequence["),
        )
        if marker in body
    ]
    stdlib: list[str] = []
    # A plain `import x` sorts above the `from` imports in the same section, and
    # one `collections.abc` line carries every name — both are what ruff would
    # rewrite the file to, and a scaffold ruff would reformat is not green when
    # it lands.
    if "math." in body:
        stdlib.append("import math")
    if "shutil." in body:
        stdlib.append("import shutil")
    if abc_names:
        stdlib.append(f"from collections.abc import {', '.join(sorted(abc_names))}")
    if "@dataclass" in body:
        stdlib.append("from dataclasses import dataclass, field")
    if typing_names:
        stdlib.append(f"from typing import {', '.join(sorted(set(typing_names)))}")

    # pydantic is the one third-party import a body may need: a family whose
    # contract *is* a validated model (a curated preset's `params_model`) cannot
    # express its own stub without it.
    pydantic_names = sorted(
        {name for name in ("BaseModel", "ConfigDict", "Field") if f"{name}(" in body}
        | ({"BaseModel"} if "BaseModel" in body else set())
    )

    # The §17.3 runtime lives in `tamtree_nodes`, not the SDK — it is an
    # implementation, not a contract. Only an ejected body (H7) reaches for it,
    # and deriving the import from the body keeps that one line from needing its
    # own parameter, exactly as the stdlib imports above do.
    runtime = sorted(
        name for name in ("execute_operation", "execute_operation_for_items") if f"{name}(" in body
    )
    header = ['"""__NAME__ — a Tamtree __FAMILY__ extension (code tier)."""', ""]
    header.extend([*stdlib, ""] if stdlib else [])
    if pydantic_names:
        header.extend([f"from pydantic import {', '.join(pydantic_names)}", ""])
    if runtime:
        # Before the facade import: `tamtree_nodes` sorts first, and a scaffold
        # whose imports ruff would reorder is not green when it lands.
        header.append(f"from tamtree_nodes.declarative import {', '.join(runtime)}")
    header.append(_import_line(sorted(spec.imports)))
    header.extend(["", "", ""])
    return "\n".join(header) + body + _plugin_module_tail(spec)


def _import_line(names: list[str]) -> str:
    """`from tamtree_plugin_sdk import ...`, wrapped the way ruff format would."""
    flat = f"from tamtree_plugin_sdk import {', '.join(names)}"
    if len(flat) <= 100:
        return flat
    inner = "\n".join(f"    {name}," for name in names)
    return f"from tamtree_plugin_sdk import (\n{inner}\n)"


def _plugin_module_tail(spec: _Family) -> str:
    if not spec.contract:
        return (
            "\n\n# The `__GROUP__` entry point points at this spec.\nCREDENTIAL_TYPE = __CLASS__\n"
        )
    return (
        "\n\n# The `__GROUP__` entry point target. A list is also accepted, if this\n"
        "# distribution ships more than one.\n"
        "EXTENSION = __CLASS__()\n"
    )


_PLUGIN_PYPROJECT = """\
[project]
name = "__NAME__"
version = "0.1.0"
description = "A Tamtree __FAMILY__ extension."
requires-python = ">=3.12"
license = "Apache-2.0"
dependencies = __DEPENDENCIES__

[project.optional-dependencies]
testing = ["tamtree-plugin-sdk[testing]"]

# Discovery is by entry point: `pip install` this wheel and the PluginRegistry
# finds it at boot. The entry-point *name* matters — for some families it is the
# id the extension resolves under. See README.md.
[project.entry-points."__GROUP__"]
__NAME__ = "__PKG__:EXTENSION"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["__PKG__"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
"""


_PLUGIN_MANIFEST = """\
# The distribution manifest the registry validates at boot (§17.8). It lives
# *inside* the import package, not next to pyproject.toml — that is where
# `importlib.resources` reads it from in an installed wheel.
[plugin]
name = "__NAME__"
version = "0.1.0"
kinds = ["__KIND__"]

[capabilities]
# Declare only what you use. `network` covers `host.http()`, `secrets` covers
# credentials, `database` gates `host.db()` and is refused unless declared —
# a plugin that declares `database` is self-host / verified-image only.
permissions = __PERMISSIONS__

# Deployment config this plugin reads through `host.setting()` — your service's
# URL, a timeout, a feature toggle. Declaring a key is what puts it on the
# allowlist; undeclared keys read as None. Every key must start with
# `__SETTINGS_PREFIX__` (your plugin's namespace), and none may look like a
# secret — no KEY, SECRET, TOKEN, PASSWORD or DSN in the name. Secrets belong in
# the credential system, which encrypts them and audits every decrypt; these are
# read from the environment and listed by name in the boot inventory.
# settings = ["__SETTINGS_PREFIX__ENDPOINT", "__SETTINGS_PREFIX__TIMEOUT_S"]

[contracts]
sdk = "^2.0"

[entry_points]
"__GROUP__" = "__PKG__:EXTENSION"
"""


_PLUGIN_CONTRACT_TEST = '''\
"""Conformance for __NAME__.

`__CONTRACT__` is the SDK's contract suite for this family: subclass it, override
its factory, and pytest collects the whole suite. `tamtree plugin test .` runs
exactly this. Keep it — the registry's boot-time check verifies member
*presence* only, so a method with the wrong signature passes boot and fails at
use. This suite (and mypy over it) is what catches that.
"""

from tamtree_plugin_sdk import __PROTOCOL__
from tamtree_plugin_sdk.testing import __CONTRACT__

from __PKG__ import __CLASS__


class Test__CLASS__(__CONTRACT__):
    def __FACTORY__(self) -> __PROTOCOL__:
        return __CLASS__()
'''


_CREDENTIAL_TYPE_TEST = '''\
"""__NAME__ declares a well-formed credential type.

There is no contract-test base for this family: it carries data, so the checks
that matter are that the spec validates and that its `type` equals the name the
entry point registers it under — a mismatch is refused at boot.
"""

from tamtree_plugin_sdk import CredentialTypeSpec

from __PKG__ import CREDENTIAL_TYPE


def test_spec_is_valid() -> None:
    assert isinstance(CREDENTIAL_TYPE, CredentialTypeSpec)
    assert CREDENTIAL_TYPE.fields


def test_type_matches_the_registered_name() -> None:
    """The entry-point name in pyproject.toml. Boot refuses a mismatch."""
    assert CREDENTIAL_TYPE.type == "__NAME__"
'''


_PLUGIN_README = """\
# __NAME__

A Tamtree **__FAMILY__** extension, code tier: a Python class behind the
`__PROTOCOL__` Protocol, discovered through the `__GROUP__` entry point and
loaded at boot.

## Develop

```sh
uv sync
uv run pytest                 # the SDK contract suite
tamtree plugin test .         # what Tamtree itself runs: manifest + contracts
```

## Install it into an instance

Code plugins load only from packages installed in the image or venv at boot —
there is no runtime install API (SEC-G1). So:

1. `pip install __NAME__` into the image (see `deploy/docker/third-party-plugins.txt`
   in the Tamtree repo for the requirements-file + Dockerfile-stage pattern).
2. Add `__NAME__` to `TAMTREE_PLUGINS_ALLOWED` — installed-but-unlisted is
   refused at boot, deliberately.
3. Restart. Discovery is boot-time.

For local iteration, `TAMTREE_DEV_PLUGINS_DIR` editable-installs a directory of
checkouts at boot. It is dev-only: a production boot with it set refuses to start.

## What the boot checks, and what it does not

The registry verifies your `tamtree-plugin.toml` (contract semver, declared kinds,
permissions) and that your class has every member `__PROTOCOL__` declares. It
checks **presence, not shape** — a method with the wrong signature passes boot
and fails when something calls it. `tests/` is what catches that, via the
contract suite and mypy. Do not delete it.

## Structure

- `__PKG__/__init__.py` — the implementation and the entry-point target.
- `__PKG__/tamtree-plugin.toml` — the manifest, **inside** the package.
- `tests/` — the contract suite.

See https://docs.tamtree.io/developer-guide/package/extension-contracts/ for the full interface
reference.
"""


# -- the declarative tier ------------------------------------------------------


def render_declarative_extension_scaffold(name: str, *, family: str) -> dict[str, str]:
    """Return {relative path: file content} for a declarative extension.

    No Python and no wheel: a YAML resource that ships inside a template package
    and installs at runtime through the normal import pipeline — which is what
    makes this the one authoring path that works on a hosted, multi-tenant install.
    """
    group = family_group(family)
    _require_tier(family, group, "declarative")
    # Honest rather than approximate: the matrix says these families accept the
    # tier, but only `KnowledgeSource` has a resource schema so far.
    gap = declarative_gap(family, group)
    if gap is not None:
        raise ScaffoldError(gap)
    pkg_dir = slug_to_package(name).replace("_", "-")

    def fill(template: str) -> str:
        return template.replace("__NAME__", name).replace("__FAMILY__", family)

    return {
        f"knowledge-sources/{pkg_dir}.yaml": fill(_DECLARATIVE_RESOURCE),
        "README.md": fill(_DECLARATIVE_README),
    }


_DECLARATIVE_RESOURCE = """\
# A declarative knowledge source (§17.10). No Python, no wheel, no restart: this
# file ships inside a template package and installs at runtime through the normal
# import pipeline — secret-scanned, draft-installed, slot-bound, promotion-gated.
#
# `params` + `credentials` + `display_name` **are** an ExtensionManifest in YAML
# form, so the studio renders this source's configuration form with no
# source-specific frontend code.
apiVersion: tamtree.dev/v1
kind: KnowledgeSource
metadata:
  name: __NAME__
spec:
  # The `source_kind` documents reference. Must be unique on the instance — a
  # code plugin of the same name wins, and the install is refused rather than
  # silently shadowed.
  kind: __NAME__
  display_name: __NAME__
  description: Replace this with where the documents come from.

  # What the user fills in. Same field vocabulary as a node's params, so
  # `display_options.show` and `load_options_method` work here too.
  params:
    - name: project
      label: Project
      type: string
      required: true

  # Declared, then bound to a real credential at install. `{credential.*}` may
  # appear in headers, query, body or `auth` — never in the URL's scheme or host,
  # where a redirect could exfiltrate the secret itself.
  credentials:
    - type: api_key

  # The generic §17.3 runtime interprets this — one executor, every declarative
  # family. `{param.x}` is substituted from the config above.
  operation:
    url: https://api.example.com/v1/projects/{param.project}/documents
    method: GET
    auth:
      kind: bearer
      credential_field: api_key
    pagination:
      mode: cursor
      cursor_param: cursor
      cursor_path: meta.next_cursor
      page_size: 100
      max_pages: 10
    response:
      format: json
      record_path: data.items

  # How one fetched record becomes an indexable document.
  records:
    id_key: id
    embed_keys: [title, body]      # concatenated into the indexed text
    metadata_keys: [status, owner] # carried for filtering; never also embedded
    uri_key: html_url
"""


_DECLARATIVE_README = """\
# __NAME__ — a declarative __FAMILY__ extension

YAML, no Python. This is the tier that installs **at runtime, on a hosted install,
with no operator involvement** — because it is data, not code.

## Install it

A declarative extension ships inside a template package:

```sh
tamtree template package .            # bundle this directory
tamtree template install <package>    # into any workspace
```

The import pipeline secret-scans the package, installs it as a draft, asks for
any credential the resource declares, and gates promotion. No `pip install`, no
restart, no operator.

## Iterate

`tamtree template validate .` parses the resource and checks it before you ship:
every `{param.x}` must name a declared param, `{credential.y}` needs a declared
credential, and a credential in the URL's scheme or host is refused outright.
Those are validation-time errors on purpose — the alternative is a confusing
runtime failure on someone else's instance, days after install.

## When to reach for the code tier instead

When a spec cannot express it: a vendor SDK, pagination this runtime does not
model, an in-process model, index lifecycle management. Then
`tamtree new plugin <name> --family <family>` — and accept that it installs into
an image at build time rather than at runtime.
"""
