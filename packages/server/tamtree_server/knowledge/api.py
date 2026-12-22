"""Knowledge bases CRUD (`/api/knowledge-bases`) — RAG.

A KB is a retrieval collection: an embedding profile + chunking config plus a
set of ingested documents (added and ingested). This module owns the
KB config surface; documents, ingestion, and the managed `knowledge.search`
tool live alongside the `KbIngestWorkflow`.
"""

import base64
import binascii
import json
import logging
import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.ids import uuid7
from tamtree_kernel.kb_config import (
    CHUNK_STRATEGIES,
    DEFAULT_CRAWL_PAGES,
    MAX_CRAWL_PAGES,
    PREP_MODES,
)
from tamtree_plugin_sdk.knowledge_provider import (
    Deletable,
    Ingestable,
    KnowledgeProviderError,
    StoreUnavailableError,
)
from tamtree_plugin_sdk.vectorstore import DEFAULT_DISTANCE_METRIC, DISTANCE_METRICS

from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.db.sql_parts import set_clause
from tamtree_server.evals.golden_set import MAX_GOLDEN_CASES, draft_cases, sample_chunks
from tamtree_server.knowledge.indexing import WORKFLOW_SOURCE_KIND
from tamtree_server.knowledge.pipeline import (
    KbPipeline,
    KbQueryPipeline,
    unknown_stages,
    unknown_transforms,
)
from tamtree_server.knowledge.providers import resolve_provider
from tamtree_server.knowledge.retrieval import (
    MAX_K,
    MAX_NEIGHBOR_RADIUS,
    MIN_K,
    KnowledgeBaseDraftError,
    KnowledgeBaseNotFoundError,
    KnowledgeBaseRestrictedError,
    KnowledgeBaseUnboundError,
    KnowledgeRetrievalService,
    UnknownKnowledgeProviderError,
)
from tamtree_server.knowledge.sync import SYNC_INTERVALS, kind_is_re_syncable
from tamtree_server.knowledge.vector_store_connections import resolve_kb_adapter
from tamtree_server.knowledge.vector_stores import UnknownVectorStoreError, resolve_adapter
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.keyset import PageLimit, keyset
from tamtree_server.platform.store_health import (
    StoreHealthOut,
    check_store_health,
    host_breakers,
    host_budget,
)
from tamtree_server.plugins.declarative import resolve_knowledge_source
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

__all__ = ["knowledge_router"]

_log = logging.getLogger(__name__)

# Built from the SDK's own list so the API surface cannot drift from the
# contract adapters implement — and so adding a metric is one edit, not three.
_METRIC_PATTERN = f"^({'|'.join(DISTANCE_METRICS)})$"
# Sourced from the SDK's contract vocabulary rather than restated,
# so the DTO, the chunker and migration 0070's CHECK cannot drift apart. From
# the SDK and not `tamtree_nodes` because this module is on the `create_app`
# import path, and the kernel boots with no plugin packages installed.
_STRATEGY_PATTERN = f"^({'|'.join(CHUNK_STRATEGIES)})$"
# `manual` is not in `SYNC_INTERVALS` — it is the absence of a
# period, not one of them — so it is added here rather than living in a second
# list the sweep would have to agree with.
_SYNC_PATTERN = f"^(manual|{'|'.join(SYNC_INTERVALS)})$"


def _validate_store(deps: V1Deps, name: str) -> None:
    """Reject a KB whose vector store no adapter provides with a 422
    listing the registered stores."""
    try:
        resolve_adapter(deps.registry, name)
    except UnknownVectorStoreError as error:
        raise ApiError(422, "validation_error", str(error)) from error


def _validate_query_pipeline(deps: V1Deps, query_pipeline: KbQueryPipeline | None) -> None:
    """Refuse a query pipeline naming a transform this instance does not have
    — at save time, not as a degraded search every time someone asks."""
    if query_pipeline is None:
        return
    missing = unknown_transforms(deps.registry, [ref.name for ref in query_pipeline.transforms])
    if missing:
        raise ApiError(
            422,
            "validation_error",
            f"query transforms not installed on this instance: {', '.join(missing)}",
        )


def _validate_pipeline(deps: V1Deps, pipeline: KbPipeline | None) -> None:
    """Refuse a pipeline naming a stage this instance does not have, with
    a 422 that says which — not an ingest that falls back on every document."""
    if pipeline is None:
        return
    missing = unknown_stages(deps.registry, pipeline)
    if missing:
        raise ApiError(
            422, "validation_error", f"not installed on this instance: {', '.join(missing)}"
        )


async def _validate_backing(
    deps: V1Deps,
    workspace_id: str,
    *,
    backing: str,
    connection_id: str | None,
    provider: str | None,
) -> str | None:
    """Refuse a backing without what it needs; return the KB's
    `vector_store` — the provider its connection names — or `None`.

    Said here, at write time, rather than left to the CHECK constraint, so the
    caller is told what to fix instead of reading a constraint name.
    """
    if backing == "vector_store":
        if not connection_id:
            raise ApiError(
                422, "validation_error", "a vector-store knowledge base needs a connection"
            )
        await _validate_connection_ref(deps, workspace_id, connection_id)
        async with _tx(deps, workspace_id) as conn:
            store = (
                await conn.execute(
                    text("SELECT provider FROM vector_store_connections WHERE id = :id"),
                    {"id": connection_id},
                )
            ).scalar_one()
        _validate_store(deps, str(store))
        return str(store)
    if not provider:
        raise ApiError(422, "validation_error", "a provider knowledge base needs a provider")
    if provider not in deps.registry.knowledge_providers():
        raise ApiError(
            422,
            "validation_error",
            f"knowledge provider {provider!r} is not installed (installed: "
            f"{', '.join(sorted(deps.registry.knowledge_providers())) or 'none'})",
        )
    return None


async def _validate_connection_ref(
    deps: V1Deps, workspace_id: str, connection_id: str | None
) -> None:
    """Refuse a KB pointed at a connection this workspace does not have.

    The FK would refuse a nonexistent id anyway, but not a *cross-workspace* one
    — RLS makes the row invisible rather than the reference invalid, so the
    insert would fail with a constraint error that reads like a bug. This says
    what is actually wrong, and says it identically for "no such connection" and
    "someone else's", which is the same rule every other cross-tenant lookup
    here follows.
    """
    if not connection_id:
        return
    async with _tx(deps, workspace_id) as conn:
        found = (
            await conn.execute(
                text("SELECT 1 FROM vector_store_connections WHERE id = :id"),
                {"id": connection_id},
            )
        ).first()
    if found is None:
        raise ApiError(422, "validation_error", f"connection {connection_id} not found")


def _guard_metric_change(deps: V1Deps, vector_store: str, chunk_count: int) -> None:
    """Refuse a distance-metric change a populated KB's store cannot honour.

    Some stores bind the distance function when the collection is created and
    cannot change it in place; letting the KB row drift would leave the setting
    claiming one thing while the store computes another. The decision is driven
    off `AdapterCapabilities.fixed_metric`, **never off a store name**, so
    it already holds for adapters that do not exist yet.

    An empty KB is always free to change: there is no collection worth keeping,
    and the next ingest creates one under the new metric. Likewise a store that
    resolves to nothing here is not blocked — the write is validated elsewhere,
    and a missing adapter is not evidence that the metric is fixed.
    """
    if chunk_count == 0:
        return
    try:
        adapter = resolve_adapter(deps.registry, vector_store)
    except UnknownVectorStoreError:
        return
    if getattr(adapter.capabilities, "fixed_metric", False):
        raise ApiError(
            409,
            "conflict",
            "This knowledge base's storage fixes the distance metric when it is"
            " created. Re-index to change the distance metric.",
        )


async def _delete_from_store(
    deps: V1Deps,
    conn: AsyncConnection,
    workspace_id: str,
    kb_id: str,
    *,
    document_ids: list[str] | None = None,
) -> None:
    """Delete a KB's content, or some documents' content, from where it lives.

    Content lives only in the KB's store — its vector-store connection
    or its provider — and no database cascade reaches either, so every delete
    of a document or a KB has to ask the store first. `document_ids=None` means
    the whole KB. An unbound KB stored nothing. A provider without `Deletable`
    cannot be asked, and raises, since saying "deleted" would be untrue.
    """
    row = (
        await conn.execute(
            text(
                "SELECT backing, vector_store, vector_store_connection_id, provider,"
                " provider_config FROM knowledge_bases WHERE id = :kb"
            ),
            {"kb": kb_id},
        )
    ).first()
    if row is None or row.backing is None:
        return
    if row.backing == "vector_store":
        adapter = await resolve_kb_adapter(
            conn,
            deps.registry,
            workspace_id=workspace_id,
            vector_store=str(row.vector_store or ""),
            connection_id=(
                str(row.vector_store_connection_id)
                if row.vector_store_connection_id is not None
                else None
            ),
        )
        if document_ids is None:
            await adapter.delete(workspace_id, kb_id)
        for document_id in document_ids or []:
            await adapter.delete(workspace_id, kb_id, document_id=document_id)
        return
    provider = await resolve_provider(
        deps.registry, workspace_id, str(row.provider or ""), dict(row.provider_config or {})
    )
    if not isinstance(provider, Deletable):
        raise KnowledgeProviderError(f"knowledge provider {row.provider!r} cannot delete documents")
    if document_ids is None:
        document_ids = [
            str(doc.id)
            for doc in (
                await conn.execute(
                    text("SELECT id FROM kb_documents WHERE kb_id = :kb"), {"kb": kb_id}
                )
            ).all()
        ]
    if document_ids:
        await provider.delete(workspace_id, kb_id, document_ids)


async def _best_effort_purge(
    deps: V1Deps, conn: AsyncConnection, workspace_id: str, kb_id: str
) -> None:
    """`_delete_from_store` for the whole KB, never failing the request: the
    store may be down, or its plugin since uninstalled, and a KB someone is
    deleting must still be deletable. Logged, so an orphaned index is findable."""
    try:
        await _delete_from_store(deps, conn, workspace_id, kb_id)
    except Exception:  # best-effort cleanup: a store failure must not fail the op
        _log.warning("best-effort store purge failed for kb %s", kb_id, exc_info=True)


knowledge_router = APIRouter(
    prefix="/api/knowledge-bases", dependencies=[Depends(require_workspace)]
)


# Retriever-filter values are metadata equality matches. Only string / integer /
# boolean scalars are allowed: the typed field rejects anything else as a
# clean 422, and these are exactly the types both the pgvector jsonb `@>` filter
# and the Qdrant `MatchValue` accept — floats are excluded because Qdrant's
# MatchValue rejects them and float equality on metadata is fragile anyway.
_FilterScalar = str | int | bool


class PrepIn(BaseModel):
    """The `prep` block a KB (or one source) applies between
    parse and chunk. Every field defaulted, so `{}` means "prepare nothing" —
    which is what every knowledge base created before this says."""

    model_config = ConfigDict(extra="forbid")

    #: Orthogonal to `mode`: redaction with `mode: none` is a perfectly
    #: ordinary configuration, and the commonest one.
    redact: bool = False
    mode: str = Field(default="none", pattern=f"^({'|'.join(PREP_MODES)})$")
    profile: str = ""
    prompt: str = Field(default="", max_length=4000)
    output: str = Field(default="replace", pattern="^(replace|abstract)$")
    #: Only meaningful for `mode: code`, and only where Code nodes run at all
    #: — the ingest refuses it on a hosted pooled tenant with the same
    #: copy the Code node uses.
    script: str = Field(default="", max_length=20000)


class KbCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    embed_profile: str = ""
    chunk_target_tokens: int = Field(default=800, ge=64, le=4000)
    chunk_overlap_pct: int = Field(default=15, ge=0, le=50)
    chunk_strategy: str = Field(default="auto", pattern=_STRATEGY_PATTERN)
    retriever_mode: str = Field(default="hybrid", pattern="^(hybrid|dense|keyword)$")
    retriever_top_k: int = Field(default=5, ge=1, le=50)
    retriever_min_score: float | None = Field(default=None, ge=0)
    retriever_filters: dict[str, _FilterScalar] = Field(default_factory=dict)
    # The lexical↔neural balance. NULL (the default) means "unweighted",
    # which retrieves identically to the earlier fusion — see migration 0066.
    retriever_hybrid_alpha: float | None = Field(default=None, ge=0, le=1)
    retriever_neighbor_radius: int = Field(default=0, ge=0, le=MAX_NEIGHBOR_RADIUS)
    #: The profile a re-ranking pass uses. Empty (the default) means no
    #: re-ranking with a dedicated model — the chat fallback still applies when
    #: a caller asks for `rerank` explicitly.
    rerank_profile: str = ""
    rerank_top_n: int | None = Field(default=None, ge=MIN_K, le=MAX_K)
    distance_metric: str = Field(default=DEFAULT_DISTANCE_METRIC, pattern=_METRIC_PATTERN)
    #: Where this KB's knowledge lives, and nothing defaults it. A
    #: `vector_store` KB names a connection (its provider becomes
    #: `vector_store`); a `provider` KB names a registered `KnowledgeProvider`.
    #: A draft may leave it out — the wizard saves the name first and
    #: asks where the knowledge lives two steps later.
    backing: Literal["vector_store", "provider"] | None = None
    vector_store_connection_id: str | None = None
    provider: str | None = None
    provider_config: dict[str, object] = Field(default_factory=dict)
    #: Parser, chunker, enrichers and on_error; `None` for the
    #: built-in stages. Stage names are checked against this instance.
    pipeline: KbPipeline | None = None
    #: Query transforms, their model profile and this KB's fusion weight;
    #: `None` for none. Transform names are checked against this instance.
    query_pipeline: KbQueryPipeline | None = None
    #: Searched only on behalf of a known end user, through a source that
    #: can filter by them.
    restricted: bool = False
    #: How often the sweep re-fetches this KB's documents.
    #: `manual` (the default) means never — the earlier behaviour.
    sync_frequency: str = Field(default="manual", pattern=_SYNC_PATTERN)
    #: What to do to a document before it is chunked. Absent means
    #: nothing, which is the earlier pipeline exactly.
    prep: PrepIn | None = None
    #: `draft` saves a knowledge base the setup wizard has not finished.
    #: Nothing can use a draft until `POST …/{id}/publish`.
    status: Literal["draft", "active"] = "active"
    #: The wizard's own state, so a draft reopens where it was left.
    draft: dict[str, object] = Field(default_factory=dict)


class KbUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    embed_profile: str | None = None
    chunk_target_tokens: int | None = Field(default=None, ge=64, le=4000)
    chunk_overlap_pct: int | None = Field(default=None, ge=0, le=50)
    chunk_strategy: str | None = Field(default=None, pattern=_STRATEGY_PATTERN)
    retriever_mode: str | None = Field(default=None, pattern="^(hybrid|dense|keyword)$")
    retriever_top_k: int | None = Field(default=None, ge=1, le=50)
    retriever_min_score: float | None = Field(default=None, ge=0)
    retriever_filters: dict[str, _FilterScalar] | None = None
    retriever_hybrid_alpha: float | None = Field(default=None, ge=0, le=1)
    retriever_neighbor_radius: int | None = Field(default=None, ge=0, le=MAX_NEIGHBOR_RADIUS)
    rerank_profile: str | None = None
    rerank_top_n: int | None = Field(default=None, ge=MIN_K, le=MAX_K)
    distance_metric: str | None = Field(default=None, pattern=_METRIC_PATTERN)
    #: Binding an unbound KB, or moving a bound one. Sent together:
    #: `backing` with a connection, or with a provider.
    backing: Literal["vector_store", "provider"] | None = None
    vector_store_connection_id: str | None = None
    provider: str | None = None
    provider_config: dict[str, object] | None = None
    #: Send `null` to return to the built-in stages.
    pipeline: KbPipeline | None = None
    #: Send `null` for no query transforms.
    query_pipeline: KbQueryPipeline | None = None
    restricted: bool | None = None
    sync_frequency: str | None = Field(default=None, pattern=_SYNC_PATTERN)
    prep: PrepIn | None = None
    #: Replaces a draft's saved wizard state. Refused on a published base.
    draft: dict[str, object] | None = None


# The `knowledge_bases` columns `update_kb` may set: every patchable field, and
# the three it derives (the backing's store, and the embedding it resets).
_KB_UPDATE_COLUMNS = frozenset(KbUpdate.model_fields) | {"vector_store", "embed_dim", "embed_model"}
_KB_JSONB_COLUMNS = (
    "retriever_filters",
    "prep",
    "provider_config",
    "pipeline",
    "query_pipeline",
    "draft",
)
_DOC_UPDATE_COLUMNS = ("title", "tags")


class KbOut(BaseModel):
    id: str
    name: str
    description: str
    embed_profile: str
    embed_dim: int
    chunk_target_tokens: int
    chunk_overlap_pct: int
    chunk_strategy: str
    retriever_mode: str
    retriever_top_k: int
    retriever_min_score: float | None
    retriever_filters: dict[str, object]
    retriever_hybrid_alpha: float | None
    retriever_neighbor_radius: int
    rerank_profile: str
    rerank_top_n: int | None
    distance_metric: str
    #: `None` for an unbound KB (one a template carried in), which
    #: refuses ingest and search with `needs_storage` until it is bound.
    backing: str | None
    #: The store a `vector_store` KB's connection names; `""` otherwise.
    vector_store: str
    #: The connection this KB's vectors live in (`vector_store` backing).
    vector_store_connection_id: str | None
    #: The registered provider a `provider` KB names, and its configuration.
    provider: str | None
    provider_config: dict[str, object]
    #: The ingest pipeline, or `None` for the built-in stages.
    pipeline: dict[str, object] | None = None
    #: The query pipeline, or `None` for none.
    query_pipeline: dict[str, object] | None = None
    #: Answers only for a known end user.
    restricted: bool = False
    #: The `provider/model` this KB's vectors were produced with;
    #: `""` until its first successful ingest records one.
    embed_model: str
    #: `last_synced_at` is None until the first sweep stamps it,
    #: which reads as "never" in the UI and as "most overdue" in the scan.
    sync_frequency: str
    last_synced_at: datetime | None
    #: The KB's preparation block. Always present, `{}` when nothing is
    #: configured — the settings card renders from it and an absent field would
    #: make "off" and "unknown" the same thing on the client.
    prep: dict[str, object]
    document_count: int
    #: How many of this KB's documents are still being worked on,
    #: and how many ended in error. Counted here rather than derived on the
    #: client because the listing never loads the documents themselves — and a
    #: card that cannot say "still working" sends people to the detail page to
    #: find out.
    active_document_count: int
    error_document_count: int
    chunk_count: int
    created_at: datetime
    updated_at: datetime
    #: `draft` until its setup wizard is finished; nothing uses a draft.
    status: Literal["draft", "active"] = "active"
    #: A draft's saved wizard state; `{}` once published.
    draft: dict[str, object] = Field(default_factory=dict)


class KbPage(BaseModel):
    items: list[KbOut]


_KB_SELECT = (
    "SELECT k.id, k.name, k.description, k.embed_profile, k.embed_dim,"
    " k.chunk_target_tokens, k.chunk_overlap_pct, k.chunk_strategy, k.prep,"
    " k.vector_store_connection_id, k.retriever_mode,"
    " k.retriever_top_k, k.retriever_min_score, k.retriever_filters,"
    " k.retriever_hybrid_alpha, k.retriever_neighbor_radius,"
    " k.rerank_profile, k.rerank_top_n,"
    " k.distance_metric, k.vector_store, k.embed_model,"
    " k.backing, k.provider, k.provider_config, k.pipeline, k.query_pipeline, k.restricted,"
    " k.sync_frequency, k.last_synced_at, k.status, k.draft,"
    " k.created_at, k.updated_at,"
    " (SELECT count(*) FROM kb_documents d WHERE d.kb_id = k.id) AS document_count,"
    " (SELECT count(*) FROM kb_documents d WHERE d.kb_id = k.id"
    "    AND d.status IN ('pending', 'ingesting')) AS active_document_count,"
    " (SELECT count(*) FROM kb_documents d WHERE d.kb_id = k.id"
    "    AND d.status = 'error') AS error_document_count,"
    " (SELECT coalesce(sum(d.chunk_count), 0) FROM kb_documents d WHERE d.kb_id = k.id)"
    " AS chunk_count"
    " FROM knowledge_bases k"
)


def _as_dict(value: object) -> dict[str, object]:
    """A jsonb column comes back as a str (asyncpg) or already-parsed dict."""
    if isinstance(value, str):
        return dict(json.loads(value))
    return dict(value) if isinstance(value, dict) else {}


def _kb_out(row: object) -> KbOut:
    r = row  # a SQLAlchemy Row; attribute access mirrors the SELECT above
    return KbOut(
        id=str(r.id),  # type: ignore[attr-defined]
        name=str(r.name),  # type: ignore[attr-defined]
        description=str(r.description or ""),  # type: ignore[attr-defined]
        embed_profile=str(r.embed_profile or ""),  # type: ignore[attr-defined]
        embed_dim=int(r.embed_dim),  # type: ignore[attr-defined]
        chunk_target_tokens=int(r.chunk_target_tokens),  # type: ignore[attr-defined]
        chunk_overlap_pct=int(r.chunk_overlap_pct),  # type: ignore[attr-defined]
        chunk_strategy=str(r.chunk_strategy),  # type: ignore[attr-defined]
        prep=_as_json_dict(r.prep),  # type: ignore[attr-defined]
        vector_store_connection_id=(
            str(r.vector_store_connection_id)  # type: ignore[attr-defined]
            if r.vector_store_connection_id is not None  # type: ignore[attr-defined]
            else None
        ),
        retriever_mode=str(r.retriever_mode),  # type: ignore[attr-defined]
        retriever_top_k=int(r.retriever_top_k),  # type: ignore[attr-defined]
        retriever_min_score=(
            float(r.retriever_min_score) if r.retriever_min_score is not None else None  # type: ignore[attr-defined]
        ),
        retriever_filters=_as_dict(r.retriever_filters),  # type: ignore[attr-defined]
        retriever_hybrid_alpha=(
            float(r.retriever_hybrid_alpha) if r.retriever_hybrid_alpha is not None else None  # type: ignore[attr-defined]
        ),
        retriever_neighbor_radius=int(r.retriever_neighbor_radius),  # type: ignore[attr-defined]
        rerank_profile=str(r.rerank_profile or ""),  # type: ignore[attr-defined]
        rerank_top_n=(int(r.rerank_top_n) if r.rerank_top_n is not None else None),  # type: ignore[attr-defined]
        distance_metric=str(r.distance_metric),  # type: ignore[attr-defined]
        backing=r.backing,  # type: ignore[attr-defined]
        vector_store=str(r.vector_store or ""),  # type: ignore[attr-defined]
        provider=r.provider,  # type: ignore[attr-defined]
        provider_config=_as_dict(r.provider_config),  # type: ignore[attr-defined]
        pipeline=_as_dict(r.pipeline) or None,  # type: ignore[attr-defined]
        query_pipeline=_as_dict(r.query_pipeline) or None,  # type: ignore[attr-defined]
        restricted=bool(r.restricted),  # type: ignore[attr-defined]
        embed_model=str(r.embed_model or ""),  # type: ignore[attr-defined]
        sync_frequency=str(r.sync_frequency),  # type: ignore[attr-defined]
        last_synced_at=r.last_synced_at,  # type: ignore[attr-defined]
        document_count=int(r.document_count),  # type: ignore[attr-defined]
        active_document_count=int(r.active_document_count),  # type: ignore[attr-defined]
        error_document_count=int(r.error_document_count),  # type: ignore[attr-defined]
        chunk_count=int(r.chunk_count),  # type: ignore[attr-defined]
        created_at=r.created_at,  # type: ignore[attr-defined]
        updated_at=r.updated_at,  # type: ignore[attr-defined]
        status="draft" if r.status == "draft" else "active",  # type: ignore[attr-defined]
        draft=_as_dict(r.draft),  # type: ignore[attr-defined]
    )


async def _load(conn: AsyncConnection, kb_id: str) -> KbOut:
    row = (await conn.execute(text(f"{_KB_SELECT} WHERE k.id = :id"), {"id": kb_id})).first()
    if row is None:
        raise ApiError(404, "not_found", f"knowledge base {kb_id} not found")
    return _kb_out(row)


@knowledge_router.get("")
async def list_kbs(ctx: WorkspaceDep, deps: DepsDep) -> KbPage:
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (await conn.execute(text(f"{_KB_SELECT} ORDER BY k.name"))).all()
    return KbPage(items=[_kb_out(row) for row in rows])


@knowledge_router.post("", status_code=201)
async def create_kb(body: KbCreate, ctx: WorkspaceDep, deps: DepsDep) -> KbOut:
    # Only a draft may be saved before anyone has chosen where it lives.
    if body.backing is None and body.status != "draft":
        raise ApiError(422, "validation_error", "choose a backing: vector_store or provider")
    vector_store = (
        await _validate_backing(
            deps,
            ctx.workspace_id,
            backing=body.backing,
            connection_id=body.vector_store_connection_id,
            provider=body.provider,
        )
        if body.backing is not None
        else None
    )
    _validate_pipeline(deps, body.pipeline)
    _validate_query_pipeline(deps, body.query_pipeline)
    kb_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        try:
            await conn.execute(
                text(
                    "INSERT INTO knowledge_bases"
                    " (id, workspace_id, name, description, embed_profile,"
                    " chunk_target_tokens, chunk_overlap_pct, chunk_strategy, prep, retriever_mode,"
                    " retriever_top_k, retriever_min_score, retriever_filters,"
                    " retriever_hybrid_alpha, retriever_neighbor_radius,"
                    " rerank_profile, rerank_top_n,"
                    " distance_metric, vector_store, vector_store_connection_id,"
                    " backing, provider, provider_config, pipeline, query_pipeline,"
                    " restricted, sync_frequency, status, draft)"
                    " VALUES (:id, :workspace_id, :name, :description, :embed_profile,"
                    " :chunk_target_tokens, :chunk_overlap_pct, :chunk_strategy,"
                    " CAST(:prep AS jsonb), :retriever_mode,"
                    " :retriever_top_k, :retriever_min_score,"
                    " CAST(:retriever_filters AS jsonb),"
                    " :retriever_hybrid_alpha, :retriever_neighbor_radius,"
                    " :rerank_profile, :rerank_top_n,"
                    " :distance_metric, :vector_store, :vector_store_connection_id,"
                    " :backing, :provider, CAST(:provider_config AS jsonb),"
                    " CAST(:pipeline AS jsonb), CAST(:query_pipeline AS jsonb),"
                    " :restricted, :sync_frequency, :status, CAST(:draft AS jsonb))"
                ),
                {
                    "id": kb_id,
                    "workspace_id": ctx.workspace_id,
                    "name": body.name,
                    "description": body.description,
                    "embed_profile": body.embed_profile,
                    "chunk_target_tokens": body.chunk_target_tokens,
                    "chunk_overlap_pct": body.chunk_overlap_pct,
                    "chunk_strategy": body.chunk_strategy,
                    "prep": _json(body.prep.model_dump() if body.prep is not None else {}),
                    "retriever_mode": body.retriever_mode,
                    "retriever_top_k": body.retriever_top_k,
                    "retriever_min_score": body.retriever_min_score,
                    "retriever_filters": json.dumps(body.retriever_filters),
                    "retriever_hybrid_alpha": body.retriever_hybrid_alpha,
                    "retriever_neighbor_radius": body.retriever_neighbor_radius,
                    "rerank_profile": body.rerank_profile,
                    "rerank_top_n": body.rerank_top_n,
                    "distance_metric": body.distance_metric,
                    "vector_store": vector_store,
                    "vector_store_connection_id": (
                        body.vector_store_connection_id if body.backing == "vector_store" else None
                    ),
                    "backing": body.backing,
                    "provider": body.provider if body.backing == "provider" else None,
                    "provider_config": json.dumps(body.provider_config),
                    "pipeline": (
                        json.dumps(body.pipeline.model_dump(mode="json"))
                        if body.pipeline is not None
                        else None
                    ),
                    "query_pipeline": (
                        json.dumps(body.query_pipeline.model_dump(mode="json"))
                        if body.query_pipeline is not None
                        else None
                    ),
                    "restricted": body.restricted,
                    "sync_frequency": body.sync_frequency,
                    "status": body.status,
                    "draft": json.dumps(body.draft if body.status == "draft" else {}),
                },
            )
        except IntegrityError as error:
            raise ApiError(
                409, "conflict", f"a knowledge base named {body.name!r} already exists"
            ) from error
        return await _load(conn, kb_id)


@knowledge_router.get("/{kb_id}")
async def get_kb(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> KbOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        return await _load(conn, kb_id)


@knowledge_router.patch("/{kb_id}")
async def update_kb(kb_id: str, body: KbUpdate, ctx: WorkspaceDep, deps: DepsDep) -> KbOut:  # noqa: C901
    fields = body.model_dump(exclude_none=True)
    # Two genuinely-nullable fields, where an explicit `null` is a real setting
    # rather than an omission: it clears the score floor, and it returns the
    # hybrid weight to "unweighted" (distinct from parking the slider at
    # 0.5, which is a choice the user made). `exclude_none` drops both, so
    # restore them when the client actually sent them, distinguished from
    # "field omitted" via model_fields_set.
    # `rerank_top_n` joins them: an explicit null means "use the KB's own k",
    # which is a different setting from any number the box could hold.
    for nullable in ("retriever_min_score", "retriever_hybrid_alpha", "rerank_top_n"):
        if nullable in body.model_fields_set and getattr(body, nullable) is None:
            fields[nullable] = None
    # Binding (or moving) a KB is one change — the backing and what it
    # needs travel together, and the other side's columns are cleared so a KB
    # never names both a connection and a provider.
    rebinding = bool({"backing", "vector_store_connection_id", "provider"} & body.model_fields_set)
    async with _tx(deps, ctx.workspace_id) as conn:
        existing = (
            await conn.execute(
                text(
                    "SELECT embed_profile, vector_store, distance_metric, backing,"
                    " vector_store_connection_id, provider, status,"
                    " (SELECT coalesce(sum(d.chunk_count), 0) FROM kb_documents d"
                    "  WHERE d.kb_id = k.id) AS chunk_count"
                    " FROM knowledge_bases k WHERE id = :id"
                ),
                {"id": kb_id},
            )
        ).first()
        if existing is None:
            raise ApiError(404, "not_found", f"knowledge base {kb_id} not found")
        # The wizard's state belongs to a draft; a published base has none.
        if "draft" in fields:
            if existing.status != "draft":
                raise ApiError(
                    409, "conflict", "this knowledge base is published; it has no draft to save"
                )
            fields["draft"] = json.dumps(fields["draft"])
        store_changed = False
        if rebinding:
            backing = body.backing or existing.backing
            if backing is None:
                raise ApiError(
                    422, "validation_error", "choose a backing: vector_store or provider"
                )
            connection_id = (
                body.vector_store_connection_id
                if "vector_store_connection_id" in body.model_fields_set
                else (
                    str(existing.vector_store_connection_id)
                    if existing.vector_store_connection_id is not None
                    else None
                )
            )
            provider = body.provider if "provider" in body.model_fields_set else existing.provider
            vector_store = await _validate_backing(
                deps,
                ctx.workspace_id,
                backing=backing,
                connection_id=connection_id,
                provider=provider,
            )
            fields["backing"] = backing
            fields["vector_store"] = vector_store
            fields["vector_store_connection_id"] = (
                connection_id if backing == "vector_store" else None
            )
            fields["provider"] = provider if backing == "provider" else None
            store_changed = (
                existing.backing != backing
                or str(existing.vector_store_connection_id or "")
                != str(fields["vector_store_connection_id"] or "")
                or (existing.provider or None) != fields["provider"]
            )
        if "provider_config" in fields:
            fields["provider_config"] = json.dumps(fields["provider_config"])
        if "pipeline" in body.model_fields_set:
            # An explicit null returns the KB to the built-in stages.
            _validate_pipeline(deps, body.pipeline)
            fields["pipeline"] = (
                json.dumps(body.pipeline.model_dump(mode="json"))
                if body.pipeline is not None
                else None
            )
        if "query_pipeline" in body.model_fields_set:
            _validate_query_pipeline(deps, body.query_pipeline)
            fields["query_pipeline"] = (
                json.dumps(body.query_pipeline.model_dump(mode="json"))
                if body.query_pipeline is not None
                else None
            )
        if "distance_metric" in fields and fields["distance_metric"] != existing.distance_metric:
            _guard_metric_change(deps, str(existing.vector_store), int(existing.chunk_count))
        if fields:
            # Changing the embedding profile invalidates existing vectors — clear
            # embed_dim so the next ingest (or a reindex) re-establishes it.
            if "embed_profile" in fields and fields["embed_profile"] != existing.embed_profile:
                fields["embed_dim"] = 0
                # And the recorded model, or the drift guard would
                # refuse the very reingest this change exists to invite.
                fields["embed_model"] = ""
            # Repointing the KB at a different store has the same reindex
            # semantics; also drop the old store's now-orphaned content —
            # through the *old* binding, before the row says otherwise.
            if store_changed:
                fields["embed_dim"] = 0
                fields["embed_model"] = ""
                await _best_effort_purge(deps, conn, ctx.workspace_id, kb_id)
            # retriever_filters is jsonb — serialize + cast; every other column
            # binds directly.
            if "retriever_filters" in fields:
                fields["retriever_filters"] = json.dumps(fields["retriever_filters"])
            # Jsonb, like the filters above. Sent whole rather than
            # merged — the card edits the block as one thing, and a partial
            # merge would make "clear the prompt" unexpressible.
            if "prep" in fields:
                fields["prep"] = json.dumps(fields["prep"])

            assignments = set_clause(fields, _KB_UPDATE_COLUMNS, jsonb=_KB_JSONB_COLUMNS)
            try:
                await conn.execute(
                    text(
                        f"UPDATE knowledge_bases SET {assignments}, updated_at = now()"
                        " WHERE id = :id"
                    ),
                    {**fields, "id": kb_id},
                )
            except IntegrityError as error:
                raise ApiError(
                    409, "conflict", f"a knowledge base named {body.name!r} already exists"
                ) from error
        return await _load(conn, kb_id)


@knowledge_router.post("/{kb_id}/publish")
async def publish_kb(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> KbOut:
    """Finish a draft. It becomes usable — agents can attach it, workflows
    and searches can read it, documents can be added — and its saved wizard
    state is dropped. Publishing a base that is already published returns it
    unchanged, so a retried Finish is harmless.

    Refused (`409 needs_storage`) while it has nowhere to live: a draft may be
    saved unbound, a published base may not be created that way."""
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text("SELECT status, backing FROM knowledge_bases WHERE id = :id"),
                {"id": kb_id},
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"knowledge base {kb_id} not found")
        if row.status == "draft":
            if row.backing is None:
                raise ApiError(
                    409, "needs_storage", "choose where this knowledge lives before finishing"
                )
            await conn.execute(
                text(
                    "UPDATE knowledge_bases SET status = 'active', draft = '{}'::jsonb,"
                    " updated_at = now() WHERE id = :id"
                ),
                {"id": kb_id},
            )
        return await _load(conn, kb_id)


@knowledge_router.post("/{kb_id}/health")
async def kb_health(
    kb_id: str, ctx: WorkspaceDep, deps: DepsDep, refresh: bool = False
) -> StoreHealthOut:
    """Is the store this KB's knowledge lives in reachable? Its connection's
    adapter, or its provider — the same answer a search would run into."""
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT backing, vector_store, vector_store_connection_id, provider,"
                    " provider_config FROM knowledge_bases WHERE id = :id"
                ),
                {"id": kb_id},
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"knowledge base {kb_id} not found")
        if row.backing is None:
            raise ApiError(409, "needs_storage", "choose where this knowledge lives first")
        try:
            if row.backing == "vector_store":
                store: object = await resolve_kb_adapter(
                    conn,
                    deps.registry,
                    workspace_id=ctx.workspace_id,
                    vector_store=str(row.vector_store or ""),
                    connection_id=str(row.vector_store_connection_id),
                )
                key = f"connection:{row.vector_store_connection_id}"
            else:
                store = await resolve_provider(
                    deps.registry,
                    ctx.workspace_id,
                    str(row.provider),
                    _as_dict(row.provider_config),
                )
                key = f"provider:{row.provider}"
        except (
            UnknownVectorStoreError,
            UnknownKnowledgeProviderError,
            KnowledgeProviderError,
        ) as error:
            raise ApiError(422, "validation_error", str(error)) from error
    return await check_store_health(
        store,
        workspace_id=ctx.workspace_id,
        key=key,
        breakers=host_breakers(deps.registry),
        budget=host_budget(deps.registry),
        refresh=refresh,
    )


@knowledge_router.delete("/{kb_id}", status_code=204, response_class=Response)
async def delete_kb(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        existing = (
            await conn.execute(
                text("SELECT vector_store FROM knowledge_bases WHERE id = :id"), {"id": kb_id}
            )
        ).first()
        if existing is None:
            raise ApiError(404, "not_found", f"knowledge base {kb_id} not found")
        # No DB cascade reaches the store, so its content goes first.
        await _best_effort_purge(deps, conn, ctx.workspace_id, kb_id)
        await conn.execute(text("DELETE FROM knowledge_bases WHERE id = :id"), {"id": kb_id})
    return Response(status_code=204)


# -- search -------------------------------------------------------------


class KbSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    k: int | None = Field(default=None, ge=MIN_K, le=MAX_K)
    mode: str | None = Field(default=None, pattern="^(hybrid|dense|keyword)$")
    alpha: float | None = Field(default=None, ge=0, le=1)
    filters: dict[str, _FilterScalar] | None = None
    threshold: float | None = None
    neighbor_radius: int | None = Field(default=None, ge=0, le=MAX_NEIGHBOR_RADIUS)
    #: `None` inherits the KB's setting; `true` re-ranks even on a KB with
    #: no rerank profile (the chat-model fallback), `false` never does.
    rerank: bool | None = None
    explain: bool = False
    #: Query transforms to run instead of the KB's own; `[]` for none.
    transforms: list[str] | None = Field(default=None, max_length=5)
    #: Pack for a context — a token budget, or the model profile whose
    #: window sets one (`""` for the default). Neither: no budget.
    token_budget: int | None = Field(default=None, ge=1, le=2_000_000)
    budget_profile: str | None = Field(default=None, max_length=200)
    order: Literal["rank", "edges"] = "rank"
    #: The whole corpus when it fits; `null` decides by whether it does.
    full_context: bool | None = None
    #: Above 1, a deep search of up to this many rounds.
    max_rounds: int | None = Field(default=None, ge=1, le=5)
    #: More knowledge bases to search with this one, as one ranked list.
    also_search: list[str] = Field(default_factory=list, max_length=9)
    #: Search as this end user — what a restricted base would show them.
    principal: str | None = Field(default=None, max_length=500)


class SearchChunkOut(BaseModel):
    id: str
    document_id: str
    document_title: str
    ord: int
    text: str
    score: float
    metadata: dict[str, object]
    dense_rank: int | None
    keyword_rank: int | None
    #: Surrounding context rather than a match. `score` is 0 and
    #: means nothing on these — the UI shows them attached to their hit
    #: rather than as results in their own right.
    is_context: bool = False
    #: The knowledge base it came from (a search can cover several).
    kb_id: str = ""


class UsedConfigOut(BaseModel):
    mode: str
    k: int
    alpha: float | None
    distance_metric: str
    embed_profile: str
    vector_store: str
    neighbor_radius: int = 0
    reranked: bool = False
    #: What ran short of what was asked, comma-joined
    #: (`dense-only`, `embed_unavailable:keyword`, …), or `None`. The playground
    #: reads it for its notice; it was declared there but never sent until now.
    degraded: str | None = None
    #: Each retrieval stage that ran, in order — "why these results".
    stages: list["StageTraceOut"] = Field(default_factory=list)


class StageTraceOut(BaseModel):
    name: str
    duration_ms: float
    input_count: int
    output_count: int
    detail: dict[str, object]


class KbSearchResponse(BaseModel):
    chunks: list[SearchChunkOut]
    used: UsedConfigOut


@knowledge_router.post("/{kb_id}/search")
async def search_kb(
    kb_id: str, body: KbSearchRequest, ctx: WorkspaceDep, deps: DepsDep
) -> KbSearchResponse:
    """Run a retrieval against a KB and return the ranked chunks.

    **SEC.** Authz is identical to the sibling KB routes — `require_workspace`
    on the router, and the service scopes every query by `workspace_id`, so a KB
    in another workspace is a 404 rather than a leak.

    Deliberately **not** wrapped in `<untrusted source="knowledge">`.
    That wrapping exists to stop retrieved text being read as instructions by a
    model; this response goes to a human in the playground and is rendered as
    data, never fed to a model. Any path that does feed a model — the agent
    tool, the flow node — keeps the wrapping.
    """
    service = _retrieval_service(deps)
    try:
        result = await service.search(
            ctx.workspace_id,
            kb_id,
            body.query,
            kb_ids=(list(dict.fromkeys([kb_id, *body.also_search])) if body.also_search else None),
            k=body.k,
            mode=body.mode,
            alpha=body.alpha,
            filters=dict(body.filters) if body.filters else None,
            threshold=body.threshold,
            neighbor_radius=body.neighbor_radius,
            rerank=body.rerank,
            explain=body.explain,
            transforms=body.transforms,
            token_budget=body.token_budget,
            budget_profile=body.budget_profile,
            order=body.order,
            full_context=body.full_context,
            max_rounds=body.max_rounds,
            principal=body.principal,
        )
    except KnowledgeBaseNotFoundError as error:
        raise ApiError(404, "not_found", f"knowledge base {kb_id} not found") from error
    except KnowledgeBaseUnboundError as error:
        raise ApiError(409, "needs_storage", str(error)) from error
    except KnowledgeBaseDraftError as error:
        raise ApiError(409, "draft", str(error)) from error
    except KnowledgeBaseRestrictedError as error:
        raise ApiError(403, "restricted", str(error)) from error
    except (UnknownVectorStoreError, UnknownKnowledgeProviderError) as error:
        raise ApiError(422, "validation_error", str(error)) from error
    except StoreUnavailableError as error:
        # decision 7: never an empty result — say the store is down.
        raise ApiError(503, "store_unavailable", str(error)) from error
    except KnowledgeProviderError as error:
        raise ApiError(502, "provider_error", str(error)) from error
    return KbSearchResponse(
        chunks=[
            SearchChunkOut(
                id=chunk.id,
                document_id=chunk.document_id,
                document_title=chunk.document_title,
                ord=chunk.ord,
                text=chunk.text,
                score=chunk.score,
                metadata=chunk.metadata,
                dense_rank=chunk.dense_rank,
                keyword_rank=chunk.keyword_rank,
                is_context=chunk.is_context,
                kb_id=chunk.kb_id,
            )
            for chunk in result.chunks
        ],
        used=UsedConfigOut(
            mode=result.used.mode,
            k=result.used.k,
            alpha=result.used.alpha,
            distance_metric=result.used.distance_metric,
            embed_profile=result.used.embed_profile,
            vector_store=result.used.vector_store,
            neighbor_radius=result.used.neighbor_radius,
            reranked=result.used.reranked,
            degraded=result.used.degraded,
            stages=[
                StageTraceOut(
                    name=stage.name,
                    duration_ms=stage.duration_ms,
                    input_count=stage.input_count,
                    output_count=stage.output_count,
                    detail=dict(stage.detail),
                )
                for stage in result.used.stages
            ],
        ),
    )


class GoldenSetRequest(BaseModel):
    count: int = Field(default=10, ge=1, le=MAX_GOLDEN_CASES)
    k: int = Field(default=5, ge=1, le=MAX_K)


class GoldenCaseOut(BaseModel):
    name: str
    input: str
    assertions: list[dict[str, object]]
    source_document_id: str


class GoldenSetOut(BaseModel):
    cases: list[GoldenCaseOut]


@knowledge_router.post("/{kb_id}/golden-set")
async def draft_golden_set(
    kb_id: str, body: GoldenSetRequest, ctx: WorkspaceDep, deps: DepsDep
) -> GoldenSetOut:
    """Draft eval cases from this KB — a question per sampled passage, each
    with a retrieval check expecting that passage. Nothing is saved: the
    drafts are a starting point a person reviews before any gate uses them."""
    service = _retrieval_service(deps)
    try:
        chunks = await service.chunks(ctx.workspace_id, kb_id)
    except KnowledgeBaseNotFoundError as error:
        raise ApiError(404, "not_found", f"knowledge base {kb_id} not found") from error
    except KnowledgeBaseUnboundError as error:
        raise ApiError(409, "needs_storage", str(error)) from error
    except KnowledgeBaseDraftError as error:
        raise ApiError(409, "draft", str(error)) from error
    if chunks is None:
        raise ApiError(
            422,
            "validation_error",
            "this knowledge base's store cannot list its passages, so a starter set cannot be"
            " drawn from it",
        )
    model = service.model_context(ctx.workspace_id, kb_id)
    try:
        samples = await sample_chunks(chunks, body.count)
        cases = await draft_cases(
            samples,
            lambda passage, system: model.complete(passage, system=system),
            k=body.k,
        )
    except StoreUnavailableError as error:
        raise ApiError(503, "store_unavailable", str(error)) from error
    return GoldenSetOut(cases=[GoldenCaseOut.model_validate(case) for case in cases])


def _retrieval_service(deps: V1Deps) -> KnowledgeRetrievalService:
    """Build the shared retrieval service from request deps.

    The model resolver is constructed per request rather than held on `V1Deps`,
    matching how `memories_api` and `studio` reach one: it is a thin wrapper
    over the same engine, and adding a field to `V1Deps` would make every test
    that composes one care about embeddings.
    """
    from tamtree_server.models.resolver import PostgresModelResolver

    if deps.crypto is None:
        raise ApiError(500, "internal", "credential crypto unavailable")
    return KnowledgeRetrievalService(
        engine=deps.db,
        registry=deps.registry,
        models=PostgresModelResolver(deps.db, deps.crypto),
    )


# -- metadata keys ------------------------------------------------------

_KEYS_LIMIT = 200


class MetadataKeyOut(BaseModel):
    name: str
    #: Always empty since: values are knowledge
    #: content and stay in the customer's store. Kept so the response shape
    #: does not change under the Studio value box, which already handles empty.
    sample_values: list[str]


class MetadataKeysOut(BaseModel):
    keys: list[MetadataKeyOut]


@knowledge_router.get("/{kb_id}/metadata-keys")
async def list_metadata_keys(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> MetadataKeysOut:
    """What this KB's chunks can be filtered on.

    Read from what was actually written rather than from a declared schema,
    because there is no declared schema: keys arrive from the document's
    structure (the `headings_path`, `page`), from the document row (the
    `title`, `tags`), and from a field map.

    Read off `kb_documents.metadata_keys`, which
    the chunk writer records at ingest, since the chunks themselves live only in
    the customer's store. Key names only.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        await _kb_exists(conn, kb_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT DISTINCT unnest(metadata_keys) AS name FROM kb_documents"
                    f" WHERE kb_id = :kb ORDER BY name LIMIT {_KEYS_LIMIT}"
                ),
                {"kb": kb_id},
            )
        ).all()
    return MetadataKeysOut(
        keys=[
            # Names only: a value is knowledge content and lives only in
            # the customer's store, so there is nothing here to sample.
            MetadataKeyOut(name=str(row.name), sample_values=[])
            for row in rows
        ]
    )


# -- workflow provenance ------------------------------------------------


#: How many recent indexing runs the KB detail page lists. A KB fed on a
#: schedule accumulates one per tick, and the question the panel answers is "is
#: the pipeline still working, and what did the last few do" — which a page of
#: ten answers and a page of a hundred buries.
_INDEXING_RUNS_LIMIT = 10


class IndexingRunOut(BaseModel):
    """One pipeline run that wrote into this knowledge base."""

    run_id: str
    flow_id: str
    flow_name: str
    status: str
    started_at: datetime | None
    finished_at: datetime | None
    #: Documents this run wrote *into this KB*, and their chunks as they stand.
    #: Counted off `kb_documents` rather than read out of the run's node outputs:
    #: the outputs are refs in the object store, so answering from them would
    #: mean a fetch per run to render a summary panel.
    documents: int
    chunks: int


class IndexingRunsOut(BaseModel):
    items: list[IndexingRunOut]


@knowledge_router.get("/{kb_id}/indexing-runs")
async def list_indexing_runs(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> IndexingRunsOut:
    """The pipeline runs that fed this knowledge base, newest first.

    **A new endpoint rather than a filter on the runs API**, which the phase
    spec asks to justify: `/api/runs` knows nothing about knowledge bases, so
    "which runs wrote into this one" is not a question it can be asked at any
    price. The join is the other way round — from `kb_documents` up to `runs` —
    and doing it in the browser would mean fetching every run in the workspace
    to discard almost all of them.

    One request answers the whole panel: the "fed by workflow" chips are its
    distinct flows, the run list is its rows, and "last indexed" is the first
    row's `finished_at`. Three requests for three views of one join would drift.

    A document whose run has since been deleted (retention) drops out rather
    than rendering as a row that links nowhere — the document itself is still
    listed in the documents table with its provenance, which is where "this came
    from a workflow" needs to survive.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        await _kb_exists(conn, kb_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT r.id AS run_id, r.flow_id, f.name AS flow_name, r.status,"
                    "       r.started_at, r.completed_at,"
                    "       count(*) AS documents, coalesce(sum(d.chunk_count), 0) AS chunks"
                    " FROM kb_documents d"
                    " JOIN runs r ON r.id = (d.source_config->>'run_id')::uuid"
                    " JOIN flows f ON f.id = r.flow_id"
                    " WHERE d.kb_id = :kb AND d.source_kind = :kind"
                    "   AND d.source_config->>'run_id' <> ''"
                    " GROUP BY r.id, r.flow_id, f.name, r.status, r.started_at, r.completed_at"
                    " ORDER BY r.started_at DESC NULLS LAST"
                    f" LIMIT {_INDEXING_RUNS_LIMIT}"
                ),
                {"kb": kb_id, "kind": WORKFLOW_SOURCE_KIND},
            )
        ).all()
    return IndexingRunsOut(
        items=[
            IndexingRunOut(
                run_id=str(row.run_id),
                flow_id=str(row.flow_id),
                flow_name=str(row.flow_name),
                status=str(row.status),
                started_at=row.started_at,
                finished_at=row.completed_at,
                documents=int(row.documents),
                chunks=int(row.chunks),
            )
            for row in rows
        ]
    )


# -- documents + ingestion -----------------------------------------------------


class FieldMapIn(BaseModel):
    """Which record fields to search on, and which to keep as filters.

    Both lists are the user's own picks from the preview endpoint's field list,
    so nothing is validated against a schema here — the file is the schema, and
    a key that has since disappeared from it simply contributes nothing to the
    records that lack it.
    """

    embed: list[str] = Field(default_factory=list, max_length=50)
    metadata: list[str] = Field(default_factory=list, max_length=50)


#: What an extension source's fetched records are stored as, echoed onto the
#: document row. The single definition lives with the source that writes it.
_RECORDS_MIME = "application/x-ndjson"

#: The kinds this endpoint knows how to build a `source_config` for. Everything
#: else is an *extension* kind — a declarative source or a plugin's — and
#: is validated by resolving it rather than by being listed here, which is what
#: keeps adding a source a matter of installing one.
_BUILTIN_SOURCE_KINDS = ("upload", "url", "crawl", "local_volume")


class DocumentCreate(BaseModel):
    #: Not a `Literal` since: a declarative source's kind is whatever its
    #: author named it, so an enum here would mean core had to ship a release
    #: per source — precisely the coupling the declarative tier exists to remove.
    #: Unknown kinds are refused by resolution, with a 422 naming what is served.
    source_kind: str = Field(min_length=1, max_length=100)
    url: str | None = None  # url and crawl kinds
    text: str | None = None  # upload kind — inline text
    content_base64: str | None = None  # upload kind — binary
    #: Upload kind — a file already in Assets (the wizard's `knowledge`
    #: folder). Its bytes, name and type are read from the asset; the asset
    #: itself is left to its own expiry.
    asset_id: str | None = None
    filename: str = ""
    mime_type: str = "text/plain"
    #: Left blank, ingest extracts one from the content (first heading,
    #: else filename, else the URI's last segment) — so setting it here is an
    #: override, and an override is never quietly replaced by extraction.
    title: str = Field(default="", max_length=300)
    tags: list[str] = Field(default_factory=list)
    #: Which record fields are searched on and which are filterable, for a
    #: CSV/JSON(L) document. Absent — the default — indexes the file as prose,
    #: which is what every document created before field maps does.
    field_map: FieldMapIn | None = None
    #: DOM scoping, for `url` and `crawl`. A crawl passes both down
    #: to every page it discovers, which is the only way a whole site can be
    #: indexed without its navigation appearing in every chunk.
    content_selector: str = Field(default="", max_length=300)
    exclude_selectors: list[str] = Field(default_factory=list)
    #: `crawl` only. Clamped rather than rejected server-side (the
    #: convention) — every value in range is servable.
    max_pages: int | None = Field(default=None, ge=1, le=MAX_CRAWL_PAGES)
    use_sitemap: bool = True
    #: `local_volume` only: an absolute path on the server, and
    #: which files under it to index. Whether the path is *readable* is not a
    #: question this model can answer — it depends on the roots the deployment
    #: configured — so it is checked by the source itself at create time.
    path: str = Field(default="", max_length=1024)
    glob: str = Field(default="", max_length=300)
    mime_allowlist: list[str] = Field(default_factory=list)
    #: What an *extension* source's own params are set to — the values the
    #: studio collected by rendering `manifest.params`. Opaque here on purpose:
    #: core validates that the source exists and lets the source validate the
    #: rest, because a key core recognised would be a key core had to know about.
    config: dict[str, Any] = Field(default_factory=dict)
    #: The credential the user bound to this document's source, for a source that
    #: declares one. Stored in `source_config` because that is where the binding
    #: lives; the ingest resolves it through `IngestContext.credential`.
    credential_id: str = Field(default="", max_length=100)


class DocumentPatch(BaseModel):
    """Editable document fields. Omitted fields are left unchanged;
    an empty `title` is a real value meaning "go back to the extracted
    one on the next ingest", so it is not treated as an omission."""

    title: str | None = Field(default=None, max_length=300)
    tags: list[str] | None = None


class DocumentOut(BaseModel):
    id: str
    kb_id: str
    source_kind: str
    uri: str
    title: str
    tags: list[str]
    mime_type: str
    status: str
    #: How far a document currently is through its ingest
    #: (`fetching|parsing|embedding|indexing`, or whatever a source reported).
    #: Empty when nothing is running — and **best-effort by contract**, so a
    #: stale or empty value while `status` is `ingesting` is normal, not a bug.
    ingest_stage: str
    error: str
    chunk_count: int
    #: An advisory note from the last ingest — the document is `ready`,
    #: but not the way it was asked for (a DOM selector that matched nothing,
    #: say). Empty when there is nothing to say. Distinct from `error`, which
    #: means the document has no usable content at all.
    warning: str
    #: The crawl (or other discovery source) that found this document.
    #: `None` for a top-level one. Surfaced so the documents table can show a
    #: site's pages under the crawl that produced them instead of as ~25
    #: unexplained sibling rows.
    parent_document_id: str | None
    #: The declarative source-spec version this document's last
    #: ingest resolved. `None` for code-tier and built-in sources, which have
    #: no spec version to record — surfaced beside `embed_model` so "why did
    #: this document change?" has one answer shape.
    source_version: int | None
    #: The run that wrote this document, for a `source_kind='workflow'`
    #: one. `None` everywhere else. Lifted out of `source_config` rather than
    #: returning that column wholesale, because a source's config holds its
    #: credentials binding and its vendor params and a documents *list* has no
    #: business carrying either — this is the one key the table renders.
    run_id: str | None
    created_at: datetime
    updated_at: datetime
    #: The asset an upload came from, lifted out of
    #: `source_config` like `run_id`. While that asset is live in Assets, a
    #: re-ingest reads the file from it instead of asking for a re-upload.
    asset_id: str | None = None


class DocumentPage(BaseModel):
    items: list[DocumentOut]
    #: Set when `limit` cut the page short; pass it back as `cursor`.
    next_cursor: str | None = None


def _document_out(row: object) -> DocumentOut:
    r = row
    return DocumentOut(
        id=str(r.id),  # type: ignore[attr-defined]
        kb_id=str(r.kb_id),  # type: ignore[attr-defined]
        source_kind=str(r.source_kind),  # type: ignore[attr-defined]
        uri=str(r.uri or ""),  # type: ignore[attr-defined]
        title=str(r.title or ""),  # type: ignore[attr-defined]
        tags=_as_tags(r.tags),  # type: ignore[attr-defined]
        source_version=(
            int(r.source_version) if r.source_version is not None else None  # type: ignore[attr-defined]
        ),
        mime_type=str(r.mime_type or ""),  # type: ignore[attr-defined]
        status=str(r.status),  # type: ignore[attr-defined]
        ingest_stage=str(r.ingest_stage or ""),  # type: ignore[attr-defined]
        error=str(r.error or ""),  # type: ignore[attr-defined]
        warning=str(r.warning or ""),  # type: ignore[attr-defined]
        parent_document_id=(
            str(r.parent_document_id) if r.parent_document_id is not None else None  # type: ignore[attr-defined]
        ),
        chunk_count=int(r.chunk_count),  # type: ignore[attr-defined]
        run_id=_workflow_run_id(r),
        created_at=r.created_at,  # type: ignore[attr-defined]
        updated_at=r.updated_at,  # type: ignore[attr-defined]
        asset_id=_source_asset_id(r),
    )


def _source_asset_id(row: object) -> str | None:
    """The asset an upload document was made from, or None."""
    config = getattr(row, "source_config", None)
    if isinstance(config, str):
        config = json.loads(config)
    value = config.get("asset_id") if isinstance(config, dict) else None
    return str(value) if value else None


def _workflow_run_id(row: object) -> str | None:
    """The run behind a workflow-written document (the `source_config`).

    Only for `source_kind='workflow'`: every other source may legitimately put
    something called `run_id` in its own config, and a row that linked to a run
    id belonging to a vendor's API would be worse than no link at all.
    """
    if str(getattr(row, "source_kind", "")) != WORKFLOW_SOURCE_KIND:
        return None
    run_id = str(_as_json_dict(getattr(row, "source_config", None)).get("run_id") or "")
    return run_id or None


_DOC_SELECT = (
    "SELECT id, kb_id, source_kind, uri, title, tags, mime_type, status, ingest_stage, error,"
    " warning, parent_document_id, chunk_count, source_version, source_config,"
    " created_at, updated_at FROM kb_documents"
)


def _clean_tags(tags: list[str]) -> list[str]:
    """Trim, drop blanks, collapse duplicates, preserve order.

    Done at the edge rather than in the database so the stored value is
    already the value a `@>` filter will be written against: `["billing", ""]`
    and `["billing"]` must not be two different documents to a tag filter.
    """
    seen: list[str] = []
    for tag in tags:
        cleaned = str(tag).strip()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen


def _as_json_dict(value: object) -> dict[str, object]:
    """A jsonb column as a mapping (str from asyncpg, or already parsed).
    A malformed value reads as empty rather than failing the read — a settings
    card cannot render an exception, and "nothing configured" is the right
    fallback for a block whose whole default is nothing."""
    if isinstance(value, str) and value:
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return dict(value) if isinstance(value, dict) else {}


def _as_tags(value: object) -> list[str]:
    """A `tags` jsonb column as a list of strings (str from asyncpg, or a
    parsed list). A malformed value reads as untagged rather than failing."""
    if isinstance(value, str) and value:
        try:
            value = json.loads(value)
        except ValueError:
            return []
    if isinstance(value, list):
        return [str(tag) for tag in value]
    return []


async def _kb_exists(conn: AsyncConnection, kb_id: str) -> None:
    row = (
        await conn.execute(text("SELECT 1 FROM knowledge_bases WHERE id = :id"), {"id": kb_id})
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"knowledge base {kb_id} not found")


def _validated_field_map(body: DocumentCreate) -> dict[str, list[str]] | None:
    """A create payload's field map, normalized, or `None` when there is none.

    Normalized here rather than at ingest so what is stored is already what the
    chunker will read — `field_map_from_config` is the same function both sides
    use, so a map the API accepted cannot be one the ingest then ignores. A map
    with no usable embed keys is a 422 rather than a silent fallback to prose:
    the user picked fields on the preview screen, and quietly indexing the raw
    file instead would look like the picker did nothing.
    """
    if body.field_map is None:
        return None
    from tamtree_nodes.knowledge.chunking import field_map_from_config

    parsed = field_map_from_config(body.field_map.model_dump())
    if parsed is None:
        raise ApiError(
            422,
            "validation_error",
            "field_map needs at least one field to search on",
        )
    return {"embed": list(parsed.embed), "metadata": list(parsed.metadata)}


async def _trigger_ingest(deps: V1Deps, workspace_id: str, document_id: str) -> None:
    """Fire `KbIngestWorkflow` on the tamtree-system namespace (best-effort: a
    dev/test boot without the system client leaves the document `pending`)."""
    if deps.temporal_system is None:
        return
    from tamtree_engine.models import KbIngestInput
    from tamtree_engine.runtime import TQ_HEAVY
    from tamtree_engine.workflows.jobs import KbIngestWorkflow

    await deps.temporal_system.start_workflow(
        KbIngestWorkflow.run,
        KbIngestInput(workspace_id=workspace_id, document_id=document_id),
        id=f"kb-ingest-{document_id}-{uuid7()}",
        task_queue=TQ_HEAVY,
    )


@knowledge_router.get("/{kb_id}/documents")
async def list_documents(
    kb_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    limit: PageLimit = None,
    cursor: str | None = None,
) -> DocumentPage:
    """Newest first.: `limit` pages it (keyset on created_at, id)."""
    ks = keyset(cursor, limit, key="created_at", row_id="id", descending=True)
    async with _tx(deps, ctx.workspace_id) as conn:
        await _kb_exists(conn, kb_id)
        rows = (
            await conn.execute(
                text(f"{_DOC_SELECT} WHERE kb_id = :kb{ks.where}{ks.order}"),
                {"kb": kb_id, **ks.params},
            )
        ).all()
    rows, next_cursor = ks.page(rows, "created_at")
    return DocumentPage(items=[_document_out(row) for row in rows], next_cursor=next_cursor)


async def _validate_source_config(
    deps: V1Deps, workspace_id: str, kind: str, config: dict[str, object]
) -> None:
    """Resolve the source, then let it refuse its own configuration.

    Through `resolve_knowledge_source`, so **both tiers answer** — a code source
    from the registry, a declarative one from this workspace's rows — and a kind
    neither serves is a 422 here rather than a document that sits at `pending`
    until someone reads a worker log. That is also what makes `local_volume`
    honest where no volume roots are configured: it never registered, so "this
    server does not offer that" is the literal truth.

    The config check itself is reflective — `getattr(source, "validate_config",
    None)` — which is the shape the sync settings used for `re_syncable` and for the same
    reason: a Protocol member would be mandatory under `runtime_checkable` and
    would refuse every source written before it. Core asks "can you check this?";
    a source that cannot is not asked, and its bad config surfaces at ingest
    exactly as it did before.
    """
    try:
        resolved = await resolve_knowledge_source(
            deps.registry, workspace_id=workspace_id, kind=kind, engine=deps.db
        )
    except KeyError as exc:
        served = sorted(deps.registry.knowledge_sources()) if deps.registry is not None else []
        raise ApiError(
            422,
            "validation_error",
            f"no source of kind {kind!r} is available on this server"
            + (f" (available: {', '.join(served)})" if served else ""),
        ) from exc
    validate = getattr(resolved.source, "validate_config", None)
    if validate is None:
        return
    try:
        validate(config)
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc


@knowledge_router.post("/{kb_id}/documents", status_code=201)
async def create_document(  # noqa: C901
    kb_id: str, body: DocumentCreate, ctx: WorkspaceDep, deps: DepsDep
) -> DocumentOut:
    await _require_storage_for_documents(deps, ctx.workspace_id, kb_id)
    if body.source_kind in ("url", "crawl"):
        if not body.url:
            raise ApiError(
                422, "validation_error", f"url is required for a {body.source_kind} document"
            )
        source_config: dict[str, object] = {"url": body.url}
        # Written only when set, so an absent key and an empty one stay
        # distinguishable — the config fingerprint hashes this dict, and
        # `{"content_selector": ""}` is not the same claim as no selector.
        selector = body.content_selector.strip()
        if selector:
            source_config["content_selector"] = selector
        # Deferred: `tamtree_nodes` is a plugin package and this module is on
        # the `create_app` import path (boots the API without it).
        from tamtree_nodes.knowledge.sources import normalize_exclude_selectors

        excludes = normalize_exclude_selectors(body.exclude_selectors)
        if excludes:
            source_config["exclude_selectors"] = excludes
        if body.source_kind == "crawl":
            source_config["max_pages"] = body.max_pages or DEFAULT_CRAWL_PAGES
            source_config["use_sitemap"] = body.use_sitemap
        uri = body.url
        # A crawl parent holds no bytes of its own; its "document" is the set of
        # pages it discovered, and calling that `text/plain` would be a lie the
        # record route could act on.
        mime_type = "text/html" if body.source_kind == "crawl" else body.mime_type
    elif body.source_kind == "local_volume":
        if not body.path:
            raise ApiError(422, "validation_error", "path is required for a server-folder document")
        source_config = {"path": body.path}
        if body.glob.strip():
            source_config["glob"] = body.glob.strip()
        allowlist = [entry.strip() for entry in body.mime_allowlist if entry.strip()]
        if allowlist:
            source_config["mime_allowlist"] = allowlist
        await _validate_source_config(deps, ctx.workspace_id, body.source_kind, source_config)
        uri = body.path
        # Like a crawl parent when it points at a folder, and settled by the
        # ingest either way — a folder discovers children and holds no bytes, a
        # single file is re-typed from its own name once read.
        mime_type = body.mime_type
    elif body.source_kind not in _BUILTIN_SOURCE_KINDS:
        # An extension source — declarative or a plugin's. Core
        # builds no config for it and validates none of its keys: the params are
        # the ones its own manifest declared, and a key core recognised here
        # would be a key core had to know about, which is the coupling
        # forbids. What core does own is that the kind resolves at all.
        source_config = dict(body.config)
        if body.credential_id:
            # Plumbing rather than a param: the binding a user made, popped by
            # the source before its operation is ever templated.
            source_config["credential_id"] = body.credential_id
        await _validate_source_config(deps, ctx.workspace_id, body.source_kind, source_config)
        uri = body.source_kind
        # Its records, once fetched. Display-only on this row — the ingest reads
        # the mime the *source* yields — but calling a paginated API `text/plain`
        # would misdescribe every such document in the table.
        mime_type = _RECORDS_MIME
    else:  # upload — store the bytes now; ingestion reads them back by content_ref
        if deps.object_store is None:
            raise ApiError(500, "internal", "object store unavailable")
        if body.asset_id:
            data, filename, upload_mime = await _asset_upload(deps, ctx.workspace_id, body)
        else:
            data, filename, upload_mime = _upload_bytes(body), body.filename, body.mime_type
        # A copy, not a reference to the asset's bytes: ingest deletes what
        # `content_ref` points at once indexed, and the asset keeps its own
        # clock in the library.
        content_ref = f"kb/{ctx.workspace_id}/{kb_id}/{uuid7()}"
        await deps.object_store.put_bytes(content_ref, data)
        source_config = {
            "content_ref": content_ref,
            "mime_type": upload_mime,
            "filename": filename,
        }
        # Remembered, so a re-ingest can read the file from Assets again
        # for as long as it is there.
        if body.asset_id:
            source_config["asset_id"] = str(body.asset_id)
        uri = filename or content_ref
        mime_type = upload_mime

    field_map = _validated_field_map(body)
    if field_map is not None:
        source_config["field_map"] = field_map

    document_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        await _kb_exists(conn, kb_id)
        await conn.execute(
            text(
                "INSERT INTO kb_documents"
                " (id, workspace_id, kb_id, source_kind, source_config, uri, mime_type,"
                "  title, tags)"
                " VALUES (:id, :ws, :kb, :kind, CAST(:config AS jsonb), :uri, :mime,"
                "  :title, CAST(:tags AS jsonb))"
            ),
            {
                "id": document_id,
                "ws": ctx.workspace_id,
                "kb": kb_id,
                "kind": body.source_kind,
                "config": _json(source_config),
                "uri": uri,
                "mime": mime_type,
                "title": body.title,
                "tags": _json(_clean_tags(body.tags)),
            },
        )
        row = (
            await conn.execute(text(f"{_DOC_SELECT} WHERE id = :id"), {"id": document_id})
        ).first()
    if row is None:
        raise ApiError(500, "internal", "document create failed")
    await _trigger_ingest(deps, ctx.workspace_id, document_id)
    return _document_out(row)


# -- structured preview -------------------------------------------------

#: How much of a file is read to describe its fields. Enough to see a hundred
#: rows of anything realistic, small enough that previewing is cheap on a file
#: nobody will ultimately index.
_PREVIEW_BYTES = 64 * 1024
_PREVIEW_RECORDS = 100
#: A JSON document cannot be truncated and still parsed — the brackets have to
#: close — so the byte window above is unusable for it and the whole body is
#: parsed instead. This is the ceiling on doing that.
_PREVIEW_MAX_JSON_BYTES = 5 * 1024 * 1024
_PREVIEW_SAMPLES = 3


class FieldPreview(BaseModel):
    name: str
    #: Up to three distinct non-empty values, as text — enough to recognise a
    #: field, never enough to be a data export.
    sample_values: list[str]
    #: `string | number | boolean | list | object`, from the first non-null
    #: value seen. A guess, and named one: ragged files are normal.
    type_guess: str


class DocumentPreview(BaseModel):
    #: `csv | json | jsonl` — echoed because the client guesses from the file
    #: name and the server decides from the mime type, and when they disagree
    #: the server's answer is the one that will run.
    format: str
    fields: list[FieldPreview]
    #: Exact when the whole file was read; scaled from the sampled fraction when
    #: it was not, which is why it is an estimate rather than a count.
    record_count_estimate: int


@knowledge_router.post("/{kb_id}/documents/preview")
async def preview_document(
    kb_id: str, body: DocumentCreate, ctx: WorkspaceDep, deps: DepsDep
) -> DocumentPreview:
    """Describe the fields in a structured file, to drive the field picker.

    Takes the same payload as document create so the client has nothing to
    reshape between previewing a file and indexing it — and so a URL that
    previews is a URL that will fetch, through the same egress policy.

    **Editor**, not viewer, even though it only reads: it exists to serve the
    add-document flow, which is editor-only, and it makes the server fetch a
    caller-supplied URL. Handing that to viewers would widen who can aim the
    server's outbound requests for no one's benefit.
    """
    from tamtree_nodes.knowledge.chunking import record_format

    async with _tx(deps, ctx.workspace_id) as conn:
        await _kb_exists(conn, kb_id)

    if body.source_kind == "local_volume":
        # The field picker previews *one* file, and a server folder is a
        # set of them whose members are not known until the walk runs. Refused
        # in its own words rather than falling through to the upload branch,
        # which would report a missing `text` nobody was asked for.
        raise ApiError(
            422,
            "validation_error",
            "field mapping is not available for a server folder; "
            "point the document at a single file to map its fields",
        )
    if body.source_kind == "url":
        if not body.url:
            raise ApiError(422, "validation_error", "url is required for a url document")
        data, mime_type, name = await _preview_fetch(body.url)
    else:
        data = _upload_bytes(body)
        mime_type, name = body.mime_type, body.filename

    fmt = record_format(mime_type, uri=name or body.url or "")
    if fmt is None:
        raise ApiError(
            422,
            "validation_error",
            "This doesn't look like a CSV or JSON file, so there are no fields to choose from.",
        )
    return _preview_fields(data, fmt)


async def _preview_fetch(url: str) -> tuple[bytes, str, str]:
    """Fetch a URL for preview through the egress-policed client (SEC).

    The same client and the same policy the `url` knowledge source uses, so a
    URL the preview accepts is one the ingest can also fetch — the alternative
    is a picker that works against an address the ingest then refuses.
    """
    from tamtree_nodes.knowledge.sources import MAX_DOCUMENT_BYTES
    from tamtree_plugin_sdk.http_client import SafeHttpClient

    from tamtree_server.platform.settings import Settings

    client = SafeHttpClient(
        block_private=Settings().egress_block_private_effective(),
        max_response_bytes=MAX_DOCUMENT_BYTES,
    )
    try:
        response = await client.get(url)
    except Exception as error:  # network, egress policy, HTTP status
        raise ApiError(422, "validation_error", f"Could not read {url}: {error}") from error
    finally:
        await client.aclose()
    mime = (response.headers.get("content-type") or "").split(";")[0].strip()
    return response.content, mime, url


def _preview_fields(data: bytes, fmt: str) -> DocumentPreview:
    """Sampled bytes → the field list the picker renders."""
    from tamtree_nodes.declarative import DeclarativeOperationError
    from tamtree_nodes.knowledge.chunking import decode_records

    sample, sampled_fraction = _preview_sample(data, fmt)
    try:
        # The same decoder the ingest will use, so a file that previews as ten
        # fields cannot ingest as something else.
        records: list[object] = list(decode_records(sample, fmt, where="This file"))
    except DeclarativeOperationError as error:
        raise ApiError(422, "validation_error", str(error)) from error

    seen = len(records)
    sampled: list[dict[str, object]] = []
    for index, record in enumerate(records[:_PREVIEW_RECORDS]):
        if not isinstance(record, dict):
            raise ApiError(
                422,
                "validation_error",
                f"Record {index + 1} is a {type(record).__name__}, not an object with fields — "
                "field mapping needs records with named fields.",
            )
        sampled.append(record)

    fields: dict[str, list[str]] = {}
    guesses: dict[str, str] = {}
    for record in sampled:
        for key, value in record.items():
            name = str(key)
            samples = fields.setdefault(name, [])
            if value is not None and name not in guesses:
                guesses[name] = _type_guess(value)
            rendered = _preview_value(value)
            if rendered and len(samples) < _PREVIEW_SAMPLES and rendered not in samples:
                samples.append(rendered)

    estimate = seen if sampled_fraction >= 1 else max(seen, round(seen / sampled_fraction))
    return DocumentPreview(
        format=fmt,
        fields=[
            FieldPreview(name=name, sample_values=samples, type_guess=guesses.get(name, "string"))
            for name, samples in fields.items()
        ],
        record_count_estimate=estimate,
    )


def _preview_sample(data: bytes, fmt: str) -> tuple[bytes, float]:
    """The bytes to parse, and what fraction of the file they are.

    Line-delimited formats truncate cleanly — cut back to the last newline and
    the partial final record is simply gone. JSON does not: half an array is not
    an array, so the whole body is parsed or the request is refused. That
    asymmetry is the format's, not a limitation worth papering over with a
    bracket-counting parser.
    """
    if fmt == "json":
        if len(data) > _PREVIEW_MAX_JSON_BYTES:
            raise ApiError(
                422,
                "validation_error",
                "This JSON file is too large to preview. Split it, or use a"
                " line-delimited (.jsonl) export.",
            )
        return data, 1.0
    if len(data) <= _PREVIEW_BYTES:
        return data, 1.0
    head = data[:_PREVIEW_BYTES]
    cut = head.rfind(b"\n")
    # No newline in 64 KB means one enormous line — for CSV that is a header
    # with no rows, which previews as fields with no samples rather than as an
    # error. Keeping the head is more useful than refusing.
    head = head[: cut + 1] if cut > 0 else head
    return head, len(head) / len(data)


def _type_guess(value: object) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int | float):
        return "number"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "object"
    return "string"


def _preview_value(value: object) -> str:
    """One sample value, short. Truncated because a field can hold an entire
    article body and the picker shows three of these on one line."""
    from tamtree_nodes.knowledge.chunking import render_value

    return render_value(value)[:80]


@knowledge_router.patch("/{kb_id}/documents/{document_id}")
async def update_document(
    kb_id: str, document_id: str, body: DocumentPatch, ctx: WorkspaceDep, deps: DepsDep
) -> DocumentOut:
    """Edit a document's title and tags.

    Neither re-ingests. A title is display-only, and tags reach the chunk
    metadata on the *next* ingest — which is stated in the UI rather than
    papered over by re-embedding a whole document because someone fixed a typo
    in a tag. `reingest` is one click away when that is what was wanted.
    """
    fields: dict[str, object] = {}
    if body.title is not None:
        fields["title"] = body.title.strip()
    if body.tags is not None:
        fields["tags"] = _json(_clean_tags(body.tags))
    async with _tx(deps, ctx.workspace_id) as conn:
        if fields:
            assignments = set_clause(fields, _DOC_UPDATE_COLUMNS, jsonb=("tags",))
            result = await conn.execute(
                text(
                    f"UPDATE kb_documents SET {assignments}, updated_at = now()"
                    " WHERE id = :id AND kb_id = :kb RETURNING id"
                ),
                {**fields, "id": document_id, "kb": kb_id},
            )
            if result.first() is None:
                raise ApiError(404, "not_found", f"document {document_id} not found")
        row = (
            await conn.execute(
                text(f"{_DOC_SELECT} WHERE id = :id AND kb_id = :kb"),
                {"id": document_id, "kb": kb_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"document {document_id} not found")
    return _document_out(row)


@knowledge_router.post("/{kb_id}/documents/{document_id}/reingest")
async def reingest_document(
    kb_id: str, document_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> DocumentOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(f"{_DOC_SELECT} WHERE id = :id AND kb_id = :kb"),
                {"id": document_id, "kb": kb_id},
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"document {document_id} not found")
        # Same reasoning as `reindex_kb` — an explicit re-ingest must do
        # the work, so it clears the change-detection state rather than
        # being skipped by it.
        await conn.execute(
            text(
                "UPDATE kb_documents SET content_hash = '', config_fingerprint = ''"
                " WHERE id = :id AND kb_id = :kb"
            ),
            {"id": document_id, "kb": kb_id},
        )
    if not await _refetchable(deps, ctx.workspace_id, row) and not await _restore_from_asset(
        deps, ctx.workspace_id, row
    ):
        return await _mark_needs_reupload(deps, ctx.workspace_id, kb_id, [str(row.id)], row)
    await _trigger_ingest(deps, ctx.workspace_id, document_id)
    return _document_out(row)


#: An upload's file is deleted once its ingest
#: finishes, so re-indexing it needs the file again. Studio flags the row.
NEEDS_REUPLOAD = "needs_reupload"


async def _refetchable(deps: V1Deps, workspace_id: str, row: Any) -> bool:
    """Whether a re-ingest of this document can get its content back.

    The same `kind_is_re_syncable` the sync sweep uses: a URL, crawl or
    connector re-reads its origin; an upload has no origin but the file, which
    Tamtree no longer holds once the document was indexed.
    """
    return await kind_is_re_syncable(
        deps.registry, workspace_id=workspace_id, kind=str(row.source_kind), engine=deps.db
    )


async def _restore_from_asset(deps: V1Deps, workspace_id: str, row: Any) -> bool:
    """Put an upload's file back from the asset it came from, if that asset
    is still live in Assets. Returns whether it did.

    The bytes go back to the document's own `content_ref` — the same key, so
    the source config (and with it the change-detection fingerprint) is
    unchanged, and ingest deletes the copy once indexed exactly as before. A
    trashed, expired or deleted asset is not "in Assets", and the document
    falls back to needing a re-upload.
    """
    if str(row.source_kind) != "upload" or deps.object_store is None:
        return False
    config = _as_dict(row.source_config)
    asset_id, content_ref = config.get("asset_id"), config.get("content_ref")
    if not asset_id or not content_ref:
        return False
    try:
        asset_uuid = str(uuid.UUID(str(asset_id)))
    except ValueError:
        return False
    from tamtree_engine import WorkspaceObjectStore

    from tamtree_server.workspace_assets import service as assets_service

    async with _tx(deps, workspace_id) as conn:
        record = await assets_service.get_asset(conn, workspace_id, asset_uuid)
    if record is None:
        return False
    data = await WorkspaceObjectStore(deps.object_store, workspace_id).get_bytes(
        record.content_storage_key
    )
    if data is None:
        return False
    await deps.object_store.put_bytes(str(content_ref), data)
    return True


async def _mark_needs_reupload(
    deps: V1Deps, workspace_id: str, kb_id: str, document_ids: list[str], row: Any = None
) -> DocumentOut:
    """Flag documents whose re-ingest needs the file again. Returns the first
    one's updated row when `row` is given (the single-document endpoint)."""
    async with _tx(deps, workspace_id) as conn:
        await conn.execute(
            text(
                "UPDATE kb_documents SET status = :status, updated_at = now()"
                " WHERE kb_id = :kb AND id = ANY(:ids)"
            ),
            {"status": NEEDS_REUPLOAD, "kb": kb_id, "ids": document_ids},
        )
        updated = (
            await conn.execute(
                text(f"{_DOC_SELECT} WHERE id = :id AND kb_id = :kb"),
                {"id": document_ids[0], "kb": kb_id},
            )
        ).first()
    return _document_out(updated if updated is not None else row)


@knowledge_router.delete(
    "/{kb_id}/documents/{document_id}", status_code=204, response_class=Response
)
async def delete_document(
    kb_id: str, document_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        found = (
            await conn.execute(
                text("SELECT id FROM kb_documents WHERE id = :id AND kb_id = :kb"),
                {"id": document_id, "kb": kb_id},
            )
        ).first()
        if found is None:
            raise ApiError(404, "not_found", f"document {document_id} not found")
        # The store first, and strictly. The row is the only record of
        # where the content went; deleting it while the store kept the chunks
        # would leave them searchable and unfindable.
        try:
            await _delete_from_store(
                deps, conn, ctx.workspace_id, kb_id, document_ids=[document_id]
            )
        except StoreUnavailableError as error:
            raise ApiError(503, "store_unavailable", f"{error}; nothing was deleted") from error
        except KnowledgeProviderError as error:
            raise ApiError(409, "cannot_delete", str(error)) from error
        await conn.execute(
            text("DELETE FROM kb_documents WHERE id = :id AND kb_id = :kb"),
            {"id": document_id, "kb": kb_id},
        )
    return Response(status_code=204)


@knowledge_router.post("/{kb_id}/reindex")
async def reindex_kb(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> DocumentPage:
    """Re-ingest every document (e.g. after an embedding-profile change).

    Clears the KB's recorded embedding provenance first. Re-index is
    exactly the action the drift guard's message tells a user to take, so it has
    to be the thing that releases the guard — otherwise the guard would refuse
    every document of the re-index it asked for. The first document through
    re-establishes `embed_model`/`embed_dim`, and the rest are then checked
    against it, so a re-index cannot itself mix two models.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        await _kb_exists(conn, kb_id)
        await conn.execute(
            text(
                "UPDATE knowledge_bases SET embed_model = '', embed_dim = 0,"
                " updated_at = now() WHERE id = :kb"
            ),
            {"kb": kb_id},
        )
        # Clear the change-detection state as well, or the skip turns
        # this into a no-op for every document whose bytes and settings are
        # unchanged. Re-index means *rebuild the vectors*; the skip exists to
        # make scheduled syncs cheap, not to overrule a user who asked for the
        # work. Without this the guard-clearing above would also never be
        # undone, leaving the KB permanently unprovenanced.
        await conn.execute(
            text(
                "UPDATE kb_documents SET content_hash = '', config_fingerprint = ''"
                " WHERE kb_id = :kb"
            ),
            {"kb": kb_id},
        )
        rows = (
            await conn.execute(
                text(f"{_DOC_SELECT} WHERE kb_id = :kb ORDER BY created_at DESC"), {"kb": kb_id}
            )
        ).all()
    # Only what can be fetched again is re-ingested. A top-level upload
    # whose asset is still in Assets is read from it; one without needs its
    # file again and is flagged; a fetched child is left alone,
    # because its parent's re-ingest re-emits it with fresh bytes.
    reupload: list[str] = []
    for row in rows:
        if await _refetchable(deps, ctx.workspace_id, row) or await _restore_from_asset(
            deps, ctx.workspace_id, row
        ):
            await _trigger_ingest(deps, ctx.workspace_id, str(row.id))
        elif row.parent_document_id is None:
            reupload.append(str(row.id))
    if reupload:
        await _mark_needs_reupload(deps, ctx.workspace_id, kb_id, reupload)
        rows = await _document_rows(deps, ctx.workspace_id, kb_id)
    return DocumentPage(items=[_document_out(row) for row in rows])


async def _document_rows(deps: V1Deps, workspace_id: str, kb_id: str) -> list[Any]:
    async with _tx(deps, workspace_id) as conn:
        return list(
            (
                await conn.execute(
                    text(f"{_DOC_SELECT} WHERE kb_id = :kb ORDER BY created_at DESC"),
                    {"kb": kb_id},
                )
            ).all()
        )


@knowledge_router.post("/{kb_id}/sync")
async def sync_kb(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> DocumentPage:
    """Re-fetch this KB's documents now, without waiting for the sweep.

    Two things make this cheap rather than a re-index in disguise, and both are
    deliberate.

    It **honours the hash skip** — unlike `reindex`, it does not clear
    `content_hash`/`config_fingerprint`. So a KB whose sources have not changed
    completes without embedding anything, which is what makes the button safe to
    press repeatedly. Re-index is still the way to force the work.

    It **skips documents that cannot be re-fetched** — an upload has no origin to
    re-read — using the same `kind_is_re_syncable` the sweep uses, so the button
    and the schedule can never disagree. Documents already `ingesting` are left
    alone for the reason the sweep leaves them: two concurrent ingests of one
    document would both rewrite its chunks.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        await _kb_exists(conn, kb_id)
        rows = (
            await conn.execute(
                text(
                    f"{_DOC_SELECT} WHERE kb_id = :kb AND status <> 'ingesting'"
                    " ORDER BY created_at DESC"
                ),
                {"kb": kb_id},
            )
        ).all()

    syncable: dict[str, bool] = {}
    started: list[object] = []
    for row in rows:
        kind = str(row.source_kind)
        if kind not in syncable:
            syncable[kind] = await kind_is_re_syncable(
                deps.registry, workspace_id=ctx.workspace_id, kind=kind, engine=deps.db
            )
        if syncable[kind]:
            started.append(row)
            await _trigger_ingest(deps, ctx.workspace_id, str(row.id))
    # Returns what it started, not the whole list: the caller asked what this
    # press did, and a response containing the uploads it deliberately skipped
    # would read as though they were queued too.
    return DocumentPage(items=[_document_out(row) for row in started])


async def _require_storage_for_documents(deps: V1Deps, workspace_id: str, kb_id: str) -> None:
    """A document needs somewhere to go before anything is stored.

    An unbound KB answers `409 needs_storage` — checked before an upload's
    bytes are written, so a refused document leaves nothing behind. A provider
    KB takes documents only when its provider ingests (`Ingestable`); one
    that fills itself from its own sources refuses them.
    """
    async with _tx(deps, workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT backing, provider, provider_config, status"
                    " FROM knowledge_bases WHERE id = :id"
                ),
                {"id": kb_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"knowledge base {kb_id} not found")
    # A draft's documents are queued when its wizard finishes, not before —
    # the pipeline it will be indexed with is still being chosen.
    if row.status == "draft":
        raise ApiError(
            409, "draft", "finish setting up this knowledge base before adding documents"
        )
    if row.backing is None:
        raise ApiError(
            409, "needs_storage", "choose where this knowledge lives before adding documents"
        )
    if row.backing == "provider":
        try:
            provider = await resolve_provider(
                deps.registry, workspace_id, str(row.provider or ""), _as_dict(row.provider_config)
            )
        except (UnknownKnowledgeProviderError, KnowledgeProviderError) as error:
            raise ApiError(422, "validation_error", str(error)) from error
        if not isinstance(provider, Ingestable):
            raise ApiError(
                409,
                "provider_has_no_ingest",
                f"knowledge provider {row.provider!r} fills itself from its own sources;"
                " add documents there",
            )


async def _asset_upload(
    deps: V1Deps, workspace_id: str, body: DocumentCreate
) -> tuple[bytes, str, str]:
    """An upload document's bytes, name and type, read from an asset. A
    file that has expired or been deleted is a `409 asset_expired` the wizard
    turns into "upload it again"."""
    from tamtree_engine import WorkspaceObjectStore

    from tamtree_server.workspace_assets import service as assets_service

    try:
        asset_id = str(uuid.UUID(str(body.asset_id)))
    except ValueError as error:
        raise ApiError(422, "validation_error", "asset_id must be a UUID") from error
    async with _tx(deps, workspace_id) as conn:
        record = await assets_service.get_asset(conn, workspace_id, asset_id)
    if record is None:
        raise ApiError(409, "asset_expired", "that file is no longer in Assets; upload it again")
    assert deps.object_store is not None  # checked by the caller
    data = await WorkspaceObjectStore(deps.object_store, workspace_id).get_bytes(
        record.content_storage_key
    )
    if data is None:
        raise ApiError(409, "asset_expired", "that file is no longer in Assets; upload it again")
    return data, body.filename or record.name, record.mime_type


def _upload_bytes(body: DocumentCreate) -> bytes:
    if body.content_base64 is not None:
        try:
            return base64.b64decode(body.content_base64, validate=True)
        except (binascii.Error, ValueError) as error:
            raise ApiError(422, "validation_error", "content_base64 is not valid base64") from error
    if body.text is not None:
        return body.text.encode("utf-8")
    raise ApiError(422, "validation_error", "an upload document needs text or content_base64")


def _json(value: dict[str, object] | list[str]) -> str:
    """Serialize for a `CAST(... AS jsonb)` bind. Takes a list as well as a
    mapping since — `tags` is a jsonb array, and a second helper that
    called `json.dumps` differently would be one too many."""
    import json

    return json.dumps(value)
