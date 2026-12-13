"""P6.1 knowledge bases CRUD (`/api/knowledge-bases`) — WS3 RAG (§17.5).

A KB is a retrieval collection: an embedding profile + chunking config plus a
set of ingested documents (added and ingested in P6.1b). This module owns the
KB config surface; documents, ingestion, and the managed `knowledge.search`
tool live alongside the `KbIngestWorkflow`.
"""

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.ids import uuid7
from tamtree_kernel.kb_config import (
    CHUNK_STRATEGIES,
    DEFAULT_CRAWL_PAGES,
    MAX_CRAWL_PAGES,
    MAX_DOCUMENT_BYTES,
    PREP_MODES,
    SUPPORTED_DOCUMENT_TYPES,
    sniff_document_type,
)
from tamtree_plugin_sdk.knowledge_provider import (
    Deletable,
    Ingestable,
    KnowledgeProviderError,
    StoreUnavailableError,
)
from tamtree_plugin_sdk.vectorstore import (
    DEFAULT_DISTANCE_METRIC,
    DISTANCE_METRICS,
    ChunkIterable,
    CollectionLifecycle,
    VectorStoreAdapter,
)

from tamtree_server.agents_api import _AGENT_ID_REFS
from tamtree_server.auth import WorkspaceDep, require_workspace
from tamtree_server.authz import AuthzDep
from tamtree_server.declarative_extensions import resolve_knowledge_source
from tamtree_server.deps import workspace_tx as _tx
from tamtree_server.golden_set import MAX_GOLDEN_CASES, draft_cases, sample_chunks
from tamtree_server.kb_sync import SYNC_INTERVALS, kind_is_re_syncable
from tamtree_server.keyset import PageLimit, keyset
from tamtree_server.knowledge_attached import (
    ATTACHED_READ_ONLY,
    AttachedIn,
    AttachedPointPage,
    NotAttached,
    browse_attached,
    validate_attach,
)
from tamtree_server.knowledge_generations import (
    active_generation,
    empty_index,
    generation_targets,
    generations,
    index_key,
    reset_generations,
)
from tamtree_server.knowledge_indexing import WORKFLOW_SOURCE_KIND, EmbeddingDriftError
from tamtree_server.knowledge_match import MatchVerdict, judge, meaning_floor
from tamtree_server.knowledge_pipeline import (
    KbPipeline,
    KbQueryPipeline,
    unknown_stages,
    unknown_transforms,
)
from tamtree_server.knowledge_providers import resolve_provider
from tamtree_server.knowledge_rebuild import (
    RebuildCoordinator,
    RebuildError,
    begin_rebuild,
    cancel_rebuild,
    needs_rebuild,
    rebuild_progress,
    swap_generation,
)
from tamtree_server.knowledge_retrieval import (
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
from tamtree_server.store_egress import EgressPolicyError
from tamtree_server.store_health import (
    StoreHealthOut,
    check_store_health,
    host_breakers,
    host_budget,
)
from tamtree_server.v1 import ApiError, DepsDep, V1Deps
from tamtree_server.vector_store_connections import resolve_kb_adapter
from tamtree_server.vector_store_resolution import ConnectionMisconfiguredError
from tamtree_server.vectorstores import UnknownVectorStoreError, resolve_adapter

__all__ = ["knowledge_router"]

_log = logging.getLogger(__name__)

# Built from the SDK's own list so the API surface cannot drift from the
# contract adapters implement — and so adding a metric is one edit, not three.
_METRIC_PATTERN = f"^({'|'.join(DISTANCE_METRICS)})$"
# P3.1 (D-K3). Sourced from the SDK's contract vocabulary rather than restated,
# so the DTO, the chunker and migration 0070's CHECK cannot drift apart. From
# the SDK and not `tamtree_nodes` because this module is on the `create_app`
# import path, and the kernel boots with no plugin packages installed (§20.1).
_STRATEGY_PATTERN = f"^({'|'.join(CHUNK_STRATEGIES)})$"
# P6.1 (D-K7). `manual` is not in `SYNC_INTERVALS` — it is the absence of a
# period, not one of them — so it is added here rather than living in a second
# list the sweep would have to agree with.
_SYNC_PATTERN = f"^(manual|{'|'.join(SYNC_INTERVALS)})$"


def _validate_store(deps: V1Deps, name: str) -> None:
    """Reject a KB whose vector store no adapter provides (§17.5) with a 422
    listing the registered stores."""
    try:
        resolve_adapter(deps.registry, name)
    except (UnknownVectorStoreError, ConnectionMisconfiguredError) as error:
        raise ApiError(422, "validation_error", str(error)) from error


def _validate_query_pipeline(deps: V1Deps, query_pipeline: KbQueryPipeline | None) -> None:
    """Refuse a query pipeline naming a transform this instance does not have
    (D3) — at save time, not as a degraded search every time someone asks."""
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
    """Refuse a pipeline naming a stage this instance does not have (C3), with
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
    """Refuse a backing without what it needs (ADR D1); return the KB's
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
    """Refuse a KB pointed at a connection this workspace does not have (P8.1).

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
    """Refuse a distance-metric change a populated KB's store cannot honour (D-K2).

    Some stores bind the distance function when the collection is created and
    cannot change it in place; letting the KB row drift would leave the setting
    claiming one thing while the store computes another. The decision is driven
    off `AdapterCapabilities.fixed_metric`, **never off a store name** (BC5), so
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
    if isinstance(adapter, CollectionLifecycle):
        return  # 2.3: a rebuild builds a new collection with the new metric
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

    ADR D1: content lives only in the KB's store — its vector-store connection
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
        # 2.2: every generation — a document may be in the active one and the
        # one a rebuild is filling, and a delete that missed either would bring
        # it back at the swap. A whole-KB purge drops each collection, so the
        # next write may build it at another width or metric.
        targets = await generation_targets(
            conn,
            deps.registry,
            workspace_id=workspace_id,
            kb_id=kb_id,
            vector_store=str(row.vector_store or ""),
            connection_id=(
                str(row.vector_store_connection_id)
                if row.vector_store_connection_id is not None
                else None
            ),
        )
        for target in targets:
            if document_ids is None:
                await empty_index(target.adapter, workspace_id, target.key)
            for document_id in document_ids or []:
                await target.adapter.delete(workspace_id, target.key, document_id=document_id)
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
# boolean scalars are allowed (P6.7): the typed field rejects anything else as a
# clean 422, and these are exactly the types both the pgvector jsonb `@>` filter
# and the Qdrant `MatchValue` accept — floats are excluded because Qdrant's
# MatchValue rejects them and float equality on metadata is fragile anyway.
_FilterScalar = str | int | bool


class PrepIn(BaseModel):
    """P7.3 (D-K14/D-K16) the `prep` block a KB (or one source) applies between
    parse and chunk. Every field defaulted, so `{}` means "prepare nothing" —
    which is what every knowledge base created before this says."""

    model_config = ConfigDict(extra="forbid")

    #: D-K16. Orthogonal to `mode`: redaction with `mode: none` is a perfectly
    #: ordinary configuration, and the commonest one.
    redact: bool = False
    mode: str = Field(default="none", pattern=f"^({'|'.join(PREP_MODES)})$")
    profile: str = ""
    prompt: str = Field(default="", max_length=4000)
    output: str = Field(default="replace", pattern="^(replace|abstract)$")
    #: Only meaningful for `mode: code`, and only where Code nodes run at all
    #: (D-DI13) — the ingest refuses it on a hosted pooled tenant with the same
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
    # D-K1: the lexical↔neural balance. NULL (the default) means "unweighted",
    # which retrieves identically to the pre-P1.1 fusion — see migration 0066.
    retriever_hybrid_alpha: float | None = Field(default=None, ge=0, le=1)
    retriever_neighbor_radius: int = Field(default=0, ge=0, le=MAX_NEIGHBOR_RADIUS)
    #: P5.2: the profile a re-ranking pass uses. Empty (the default) means no
    #: re-ranking with a dedicated model — the chat fallback still applies when
    #: a caller asks for `rerank` explicitly.
    rerank_profile: str = ""
    rerank_top_n: int | None = Field(default=None, ge=MIN_K, le=MAX_K)
    distance_metric: str = Field(default=DEFAULT_DISTANCE_METRIC, pattern=_METRIC_PATTERN)
    #: ADR D1: where this KB's knowledge lives, and nothing defaults it. A
    #: `vector_store` KB names a connection (its provider becomes
    #: `vector_store`); a `provider` KB names a registered `KnowledgeProvider`.
    #: H2: a draft may leave it out — the wizard saves the name first and
    #: asks where the knowledge lives two steps later.
    backing: Literal["vector_store", "provider"] | None = None
    vector_store_connection_id: str | None = None
    provider: str | None = None
    provider_config: dict[str, object] = Field(default_factory=dict)
    #: C3 (ADR D2): parser, chunker, enrichers and on_error; `None` for the
    #: built-in stages. Stage names are checked against this instance.
    pipeline: KbPipeline | None = None
    #: D3: query transforms, their model profile and this KB's fusion weight;
    #: `None` for none. Transform names are checked against this instance.
    query_pipeline: KbQueryPipeline | None = None
    #: G2: searched only on behalf of a known end user, through a source that
    #: can filter by them.
    restricted: bool = False
    #: P6.1 (D-K7): how often the sweep re-fetches this KB's documents.
    #: `manual` (the default) means never — the pre-P6.1 behaviour.
    sync_frequency: str = Field(default="manual", pattern=_SYNC_PATTERN)
    #: P7.3: what to do to a document before it is chunked. Absent means
    #: nothing, which is the pre-P7.3 pipeline exactly (BC1).
    prep: PrepIn | None = None
    #: H2: `draft` saves a knowledge base the setup wizard has not finished.
    #: Nothing can use a draft until `POST …/{id}/publish`.
    status: Literal["draft", "active"] = "active"
    #: H2: the wizard's own state, so a draft reopens where it was left.
    draft: dict[str, object] = Field(default_factory=dict)
    #: ADR D3: `attached` reads an existing collection on the chosen
    #: connection, read-only, through `attached`'s mapping.
    mode: Literal["managed", "attached"] = "managed"
    attached: AttachedIn | None = None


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
    #: ADR D1: binding an unbound KB, or moving a bound one. Sent together:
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
    #: H2: replaces a draft's saved wizard state. Refused on a published base.
    draft: dict[str, object] | None = None


class RebuildOut(BaseModel):
    """Knowledge indexing 2.3: a rebuild in progress — the generation being
    built, on which settings, and how many documents are in it."""

    generation: int
    started_at: datetime
    total: int
    done: int
    #: Will not get there without someone acting: a failed ingest, an upload
    #: whose file is gone, or something a workflow wrote.
    failed: int
    pending: int
    embed_profile: str
    connection_id: str | None
    metric: str


class KbIndexOut(BaseModel):
    """Knowledge indexing 2.2/2.3: the index behind a vector-store KB."""

    #: The generation search reads.
    generation: int
    #: Saved settings (model, store, metric) that differ from what the
    #: vectors were made with, and apply once a rebuild swaps.
    needs_rebuild: bool
    rebuild: RebuildOut | None = None
    #: 2.4: collections a drop failed to remove, retried every few minutes.
    pending_drops: int = 0


class RebuildPreflightOut(BaseModel):
    """What a rebuild will do, for the dialog that asks before starting one."""

    documents: int
    #: Uploads whose file is gone and documents a workflow wrote: they keep
    #: answering until the swap, and are not searchable after it.
    cannot_rebuild: int
    #: The documents' recorded tokens, which is what the embedding bill counts.
    tokens: int
    #: `None` when the embedding model has no price recorded.
    cost_usd: float | None
    #: The rebuild builds in another connection (a store move).
    moving: bool
    #: The store can build a second collection beside the first.
    supported: bool
    detail: str = ""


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
    #: ADR D1: `None` for an unbound KB (one a template carried in), which
    #: refuses ingest and search with `needs_storage` until it is bound.
    backing: str | None
    #: The store a `vector_store` KB's connection names; `""` otherwise.
    vector_store: str
    #: P8.1: the connection this KB's vectors live in (`vector_store` backing).
    vector_store_connection_id: str | None
    #: The registered provider a `provider` KB names, and its configuration.
    provider: str | None
    provider_config: dict[str, object]
    #: C3: the ingest pipeline, or `None` for the built-in stages.
    pipeline: dict[str, object] | None = None
    #: D3: the query pipeline, or `None` for none.
    query_pipeline: dict[str, object] | None = None
    #: G2: answers only for a known end user.
    restricted: bool = False
    #: P3.4: the `provider/model` this KB's vectors were produced with;
    #: `""` until its first successful ingest records one.
    embed_model: str
    #: P6.1 (D-K7). `last_synced_at` is None until the first sweep stamps it,
    #: which reads as "never" in the UI and as "most overdue" in the scan.
    sync_frequency: str
    last_synced_at: datetime | None
    #: P7.3: the KB's preparation block. Always present, `{}` when nothing is
    #: configured — the settings card renders from it and an absent field would
    #: make "off" and "unknown" the same thing on the client.
    prep: dict[str, object]
    document_count: int
    #: P6.3 (D-K6): how many of this KB's documents are still being worked on,
    #: and how many ended in error. Counted here rather than derived on the
    #: client because the listing never loads the documents themselves — and a
    #: card that cannot say "still working" sends people to the detail page to
    #: find out.
    active_document_count: int
    error_document_count: int
    chunk_count: int
    created_at: datetime
    updated_at: datetime
    #: H2: `draft` until its setup wizard is finished; nothing uses a draft.
    status: Literal["draft", "active"] = "active"
    #: H2: a draft's saved wizard state; `{}` once published.
    draft: dict[str, object] = Field(default_factory=dict)
    #: 2.2/2.3: the index behind a vector-store KB, on the detail read only.
    index: KbIndexOut | None = None
    #: ADR D3: `attached` reads an existing collection, read-only; `managed`
    #: is every other knowledge base.
    mode: Literal["managed", "attached"] = "managed"
    #: ADR D3: the collection an attached base reads, and its mapping.
    attached: AttachedIn | None = None


class KbPage(BaseModel):
    items: list[KbOut]


_SELECT = (
    "SELECT k.id, k.name, k.description, k.embed_profile, k.embed_dim,"
    " k.chunk_target_tokens, k.chunk_overlap_pct, k.chunk_strategy, k.prep,"
    " k.vector_store_connection_id, k.retriever_mode,"
    " k.retriever_top_k, k.retriever_min_score, k.retriever_filters,"
    " k.retriever_hybrid_alpha, k.retriever_neighbor_radius,"
    " k.rerank_profile, k.rerank_top_n,"
    " k.distance_metric, k.vector_store, k.embed_model,"
    " k.backing, k.provider, k.provider_config, k.pipeline, k.query_pipeline, k.restricted,"
    " k.sync_frequency, k.last_synced_at, k.status, k.draft, k.mode, k.attached,"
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
        mode="attached" if r.mode == "attached" else "managed",  # type: ignore[attr-defined]
        attached=(
            AttachedIn.model_validate(_as_dict(r.attached))  # type: ignore[attr-defined]
            if _as_dict(r.attached)  # type: ignore[attr-defined]
            else None
        ),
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
    row = (await conn.execute(text(f"{_SELECT} WHERE k.id = :id"), {"id": kb_id})).first()
    if row is None:
        raise ApiError(404, "not_found", f"knowledge base {kb_id} not found")
    out = _kb_out(row)
    if out.backing == "vector_store":
        out.index = await _index_out(conn, kb_id)
    return out


async def _index_out(conn: AsyncConnection, kb_id: str) -> KbIndexOut:
    generation = (
        await conn.execute(
            text("SELECT active_generation FROM knowledge_bases WHERE id = :kb"), {"kb": kb_id}
        )
    ).scalar()
    progress = await rebuild_progress(conn, kb_id)
    drops = (
        await conn.execute(
            text("SELECT count(*) FROM kb_store_tombstones WHERE kb_id = :kb"), {"kb": kb_id}
        )
    ).scalar()
    return KbIndexOut(
        generation=int(generation or 0),
        needs_rebuild=await needs_rebuild(conn, kb_id),
        rebuild=(
            RebuildOut(
                generation=progress.generation,
                started_at=progress.started_at,
                total=progress.total,
                done=progress.done,
                failed=progress.failed,
                pending=progress.pending,
                embed_profile=progress.embed_profile,
                connection_id=progress.connection_id,
                metric=progress.metric,
            )
            if progress is not None
            else None
        ),
        pending_drops=int(drops or 0),
    )


@knowledge_router.get("")
async def list_kbs(ctx: WorkspaceDep, deps: DepsDep) -> KbPage:
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (await conn.execute(text(f"{_SELECT} ORDER BY k.name"))).all()
    return KbPage(items=[_kb_out(row) for row in rows])


@knowledge_router.post("", status_code=201)
async def create_kb(body: KbCreate, ctx: WorkspaceDep, deps: DepsDep) -> KbOut:
    # H2: only a draft may be saved before anyone has chosen where it lives.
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
    distance_metric = body.distance_metric
    if body.mode == "attached":
        # ADR D3: checked against the collection before anything is saved.
        if body.backing != "vector_store" or not body.vector_store_connection_id:
            raise ApiError(
                422,
                "validation_error",
                "an attached knowledge base names a vector store connection",
            )
        if body.attached is None:
            raise ApiError(422, "validation_error", "name the collection to attach and its fields")
        if body.status == "draft":
            raise ApiError(422, "validation_error", "an attached knowledge base is never a draft")
        info = await validate_attach(
            deps,
            ctx.workspace_id,
            connection_id=body.vector_store_connection_id,
            vector_store=str(vector_store or ""),
            embed_profile=body.embed_profile,
            attached=body.attached,
        )
        distance_metric = info.metric or DEFAULT_DISTANCE_METRIC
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
                    " restricted, sync_frequency, status, draft, mode, attached)"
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
                    " :restricted, :sync_frequency, :status, CAST(:draft AS jsonb),"
                    " :mode, CAST(:attached AS jsonb))"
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
                    "distance_metric": distance_metric,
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
                    "mode": body.mode,
                    "attached": (
                        body.attached.model_dump_json()
                        if body.mode == "attached" and body.attached is not None
                        else None
                    ),
                },
            )
        except IntegrityError as error:
            raise ApiError(
                409, "conflict", f"a knowledge base named {body.name!r} already exists"
            ) from error
        return await _load(conn, kb_id)


class DocumentTypeOut(BaseModel):
    label: str
    mime: str
    extensions: list[str]


class DocumentTypesOut(BaseModel):
    """What an upload may be (knowledge indexing 1.6). Studio's dropzone reads
    this rather than keeping its own list, so the two cannot drift."""

    types: list[DocumentTypeOut]
    max_bytes: int


@knowledge_router.get("/document-types")
async def document_types(ctx: WorkspaceDep) -> DocumentTypesOut:
    """Knowledge indexing 1.6: the file types an upload may be, and how large.
    Declared before `/{kb_id}`, like `indexing-health`."""
    del ctx
    return DocumentTypesOut(
        types=[
            DocumentTypeOut(label=t.label, mime=t.mime, extensions=list(t.extensions))
            for t in SUPPORTED_DOCUMENT_TYPES
        ],
        max_bytes=MAX_DOCUMENT_BYTES,
    )


class IndexingHealthOut(BaseModel):
    """Whether anything is polling the ingest queue (knowledge indexing 1.4).

    `online` when both a workflow and an activity poller are attached to
    `tq-heavy`; `offline` when either is missing, which is when a new document
    sits `pending` with nobody to pick it up; `unknown` when this API has no
    Temporal client or could not ask."""

    worker: Literal["online", "offline", "unknown"]
    checked_at: datetime


#: How long one answer is reused. Studio polls this while documents are
#: queued, and the poller list only changes when a worker comes or goes.
_HEALTH_TTL_S = 30.0
_health_cache: dict[str, tuple[float, IndexingHealthOut]] = {}


@knowledge_router.get("/indexing-health")
async def indexing_health(ctx: WorkspaceDep, deps: DepsDep) -> IndexingHealthOut:
    """Is the indexing worker there? Studio's banner reads it, so a document
    stuck at `pending` says why instead of spinning. Declared before `/{kb_id}`
    so that route does not take the name for an id. Answers about the
    deployment, not the workspace, so one cached answer serves every caller."""
    del ctx
    client = deps.temporal_system
    if client is None:
        return IndexingHealthOut(worker="unknown", checked_at=datetime.now(UTC))
    key = str(getattr(client, "namespace", ""))
    now = time.monotonic()
    cached = _health_cache.get(key)
    if cached is not None and cached[0] > now:
        return cached[1]
    answer = IndexingHealthOut(
        worker=await _ingest_queue_health(client), checked_at=datetime.now(UTC)
    )
    _health_cache[key] = (now + _HEALTH_TTL_S, answer)
    return answer


async def _ingest_queue_health(client: Any) -> Literal["online", "offline", "unknown"]:
    from tamtree_engine.runtime import TQ_HEAVY
    from temporalio.api.enums.v1 import TaskQueueType
    from temporalio.api.taskqueue.v1 import TaskQueue
    from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest

    try:
        for queue_type in (
            TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW,
            TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY,
        ):
            described = await client.workflow_service.describe_task_queue(
                DescribeTaskQueueRequest(
                    namespace=client.namespace,
                    task_queue=TaskQueue(name=TQ_HEAVY),
                    task_queue_type=queue_type,
                )
            )
            if not described.pollers:
                return "offline"
    except Exception:  # Temporal unreachable: say so rather than guess
        _log.warning("could not describe the ingest task queue", exc_info=True)
        return "unknown"
    return "online"


@knowledge_router.get("/{kb_id}")
async def get_kb(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> KbOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        return await _load(conn, kb_id)


@knowledge_router.patch("/{kb_id}")
async def update_kb(kb_id: str, body: KbUpdate, ctx: WorkspaceDep, deps: DepsDep) -> KbOut:
    fields = body.model_dump(exclude_none=True)
    # Two genuinely-nullable fields, where an explicit `null` is a real setting
    # rather than an omission: it clears the score floor, and it returns the
    # hybrid weight to "unweighted" (D-K1 — distinct from parking the slider at
    # 0.5, which is a choice the user made). `exclude_none` drops both, so
    # restore them when the client actually sent them, distinguished from
    # "field omitted" via model_fields_set.
    # `rerank_top_n` joins them: an explicit null means "use the KB's own k",
    # which is a different setting from any number the box could hold.
    for nullable in ("retriever_min_score", "retriever_hybrid_alpha", "rerank_top_n"):
        if nullable in body.model_fields_set and getattr(body, nullable) is None:
            fields[nullable] = None
    # ADR D1: binding (or moving) a KB is one change — the backing and what it
    # needs travel together, and the other side's columns are cleared so a KB
    # never names both a connection and a provider.
    rebinding = bool({"backing", "vector_store_connection_id", "provider"} & body.model_fields_set)
    async with _tx(deps, ctx.workspace_id) as conn:
        existing = (
            await conn.execute(
                text(
                    "SELECT embed_profile, vector_store, distance_metric, backing,"
                    " vector_store_connection_id, provider, status, mode,"
                    " (SELECT coalesce(sum(d.chunk_count), 0) FROM kb_documents d"
                    "  WHERE d.kb_id = k.id) AS chunk_count"
                    " FROM knowledge_bases k WHERE id = :id"
                ),
                {"id": kb_id},
            )
        ).first()
        if existing is None:
            raise ApiError(404, "not_found", f"knowledge base {kb_id} not found")
        # ADR D3: an attached base's model, store and metric are the
        # collection's; changing one would only stop it matching. Attach again.
        fixed = {
            "embed_profile",
            "backing",
            "vector_store_connection_id",
            "provider",
            "provider_config",
            "distance_metric",
        }
        if existing.mode == "attached" and fixed & body.model_fields_set:
            raise ApiError(
                409,
                ATTACHED_READ_ONLY,
                "an attached knowledge base keeps the model, store and metric of its"
                " collection; to change them, attach it again",
            )
        # H2: the wizard's state belongs to a draft; a published base has none.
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
        # 2.3: what a change to how vectors are made means. A vector-store KB
        # with vectors keeps serving them from its active generation, made the
        # old way, and the KB row saves the new settings for a rebuild to apply
        # (build a new generation, then swap): nothing is purged or cleared,
        # and the KB reports `needs_rebuild`. One with nothing indexed yet, or
        # moving to or from a provider, has nothing to keep: the change applies
        # now, on one empty generation.
        profile_changed = (
            "embed_profile" in fields and fields["embed_profile"] != existing.embed_profile
        )
        metric_changed = (
            "distance_metric" in fields and fields["distance_metric"] != existing.distance_metric
        )
        stays_in_a_store = existing.backing == "vector_store" and (
            fields.get("backing", existing.backing) == "vector_store"
        )
        applies_now = (profile_changed or store_changed or metric_changed) and not (
            stays_in_a_store and int(existing.chunk_count) > 0
        )
        if fields:
            if applies_now:
                # P6.1b / P3.4: the next write establishes the model and width.
                fields["embed_dim"] = 0
                fields["embed_model"] = ""
                # Through the *old* binding, before the row says otherwise.
                await _best_effort_purge(deps, conn, ctx.workspace_id, kb_id)
            # retriever_filters is jsonb — serialize + cast; every other column
            # binds directly.
            if "retriever_filters" in fields:
                fields["retriever_filters"] = json.dumps(fields["retriever_filters"])
            # P7.3: jsonb, like the filters above. Sent whole rather than
            # merged — the card edits the block as one thing, and a partial
            # merge would make "clear the prompt" unexpressible.
            if "prep" in fields:
                fields["prep"] = json.dumps(fields["prep"])

            _JSONB_FIELDS = (
                "retriever_filters",
                "prep",
                "provider_config",
                "pipeline",
                "query_pipeline",
                "draft",
            )

            def _assign(key: str) -> str:
                return (
                    f"{key} = CAST(:{key} AS jsonb)" if key in _JSONB_FIELDS else f"{key} = :{key}"
                )

            assignments = ", ".join(_assign(key) for key in fields)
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
            if applies_now:
                await reset_generations(conn, kb_id)
        return await _load(conn, kb_id)


class KbUsageItem(BaseModel):
    id: str
    name: str


class KbUsageFlow(BaseModel):
    id: str
    name: str
    #: `crew` or a workflow's own type.
    flow_type: str
    #: The agent it reaches this knowledge base through; `None` when a step of
    #: its own names it.
    via_agent: str | None = None


class KbUsageOut(BaseModel):
    """5.5: what uses this knowledge base right now: agents whose current
    version attaches it, and the crews and workflows whose live graph runs
    one of those agents or searches or writes it in a step of their own.
    Drafts are left out, as the agent page's usage leaves them out."""

    agents: list[KbUsageItem]
    flows: list[KbUsageFlow]


_KB_AGENTS = (
    "SELECT a.id, a.name FROM agents a"
    " JOIN agent_knowledge k ON k.agent_version_id = a.active_version_id"
    " WHERE k.knowledge_base_id = :kb ORDER BY a.name"
)
_KB_FLOWS_VIA_AGENTS = (
    "SELECT DISTINCT f.id, f.name, f.flow_type::text AS flow_type, ref.agent_id"
    " FROM flows f JOIN flow_versions fv ON fv.id = f.active_version_id"
    " CROSS JOIN LATERAL jsonb_array_elements("
    "   CASE WHEN jsonb_typeof(fv.definition -> 'nodes') = 'array'"
    "   THEN fv.definition -> 'nodes' ELSE '[]'::jsonb END) AS node"
    f" CROSS JOIN LATERAL {_AGENT_ID_REFS}"
    " WHERE ref.agent_id = ANY(:agents)"
)
_KB_FLOWS_DIRECT = (
    "SELECT DISTINCT f.id, f.name, f.flow_type::text AS flow_type"
    " FROM flows f JOIN flow_versions fv ON fv.id = f.active_version_id"
    " CROSS JOIN LATERAL jsonb_array_elements("
    "   CASE WHEN jsonb_typeof(fv.definition -> 'nodes') = 'array'"
    "   THEN fv.definition -> 'nodes' ELSE '[]'::jsonb END) AS node"
    " WHERE node -> 'params' ->> 'kb_id' = :kb"
    "  OR (jsonb_typeof(node -> 'params' -> 'kb_ids') = 'array'"
    "      AND node -> 'params' -> 'kb_ids' ? :kb)"
)


@knowledge_router.get("/{kb_id}/usage")
async def kb_usage(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> KbUsageOut:
    """5.5: who would notice if this knowledge base changed or went away."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _kb_exists(conn, kb_id)
        agents = (await conn.execute(text(_KB_AGENTS), {"kb": kb_id})).all()
        names = {str(row.id): str(row.name) for row in agents}
        via = (
            (await conn.execute(text(_KB_FLOWS_VIA_AGENTS), {"agents": list(names)})).all()
            if names
            else []
        )
        direct = (await conn.execute(text(_KB_FLOWS_DIRECT), {"kb": kb_id})).all()
    flows: dict[str, KbUsageFlow] = {}
    for row in direct:
        flows[str(row.id)] = KbUsageFlow(
            id=str(row.id), name=str(row.name), flow_type=str(row.flow_type)
        )
    for row in via:
        flows.setdefault(
            str(row.id),
            KbUsageFlow(
                id=str(row.id),
                name=str(row.name),
                flow_type=str(row.flow_type),
                via_agent=names.get(str(row.agent_id)),
            ),
        )
    return KbUsageOut(
        agents=[KbUsageItem(id=key, name=value) for key, value in names.items()],
        flows=sorted(flows.values(), key=lambda flow: flow.name.lower()),
    )


@knowledge_router.post("/{kb_id}/publish")
async def publish_kb(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> KbOut:
    """H2: finish a draft. It becomes usable — agents can attach it, workflows
    and searches can read it, documents can be added — and its saved wizard
    state is dropped. Publishing a base that is already published returns it
    unchanged, so a retried Finish is harmless.

    Refused (`409 needs_storage`) while it has nowhere to live: a draft may be
    saved unbound, a published base may not be created that way (ADR D1)."""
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
    """B5: is the store this KB's knowledge lives in reachable? Its connection's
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
                text(
                    "SELECT backing, vector_store, vector_store_connection_id, mode"
                    " FROM knowledge_bases WHERE id = :id"
                ),
                {"id": kb_id},
            )
        ).first()
        if existing is None:
            raise ApiError(404, "not_found", f"knowledge base {kb_id} not found")
        # ADR D3: an attached base's collection is not Tamtree's: deleting the
        # base forgets it and drops, purges or retries nothing in the store.
        attached = existing.mode == "attached"
        # 2.4: a vector-store KB's collections — every generation's — are
        # dropped once the row is gone, outside this transaction, and a drop
        # that fails is retried by the sweep. A provider's documents are the
        # provider's to delete, first (ADR D1: no cascade reaches either).
        held = (
            await generations(conn, kb_id)
            if existing.backing == "vector_store" and not attached
            else []
        )
        if existing.backing == "provider":
            await _best_effort_purge(deps, conn, ctx.workspace_id, kb_id)
        await conn.execute(text("DELETE FROM knowledge_bases WHERE id = :id"), {"id": kb_id})
    coordinator = RebuildCoordinator(engine=deps.db, registry=deps.registry)
    for generation in held:
        await coordinator.drop(
            ctx.workspace_id,
            connection_id=generation.connection_id
            or (
                str(existing.vector_store_connection_id)
                if existing.vector_store_connection_id is not None
                else None
            ),
            vector_store=str(existing.vector_store or ""),
            key=generation.key,
            kb_id=kb_id,
            reason="kb_deleted",
        )
    # 1.5: and every file kept under it — uploads' originals included. Nothing
    # else swept this prefix: the binary GC only walks `ws/{ws}/binary`.
    if deps.object_store is not None:
        try:
            await deps.object_store.delete_prefix(f"kb/{ctx.workspace_id}/{kb_id}/")
        except Exception:  # the base is gone; an orphaned file is logged, not fatal
            _log.warning("could not delete the stored files of kb %s", kb_id, exc_info=True)
    return Response(status_code=204)


# -- search (P1.2) -------------------------------------------------------------


class KbSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    k: int | None = Field(default=None, ge=MIN_K, le=MAX_K)
    mode: str | None = Field(default=None, pattern="^(hybrid|dense|keyword)$")
    alpha: float | None = Field(default=None, ge=0, le=1)
    filters: dict[str, _FilterScalar] | None = None
    threshold: float | None = None
    neighbor_radius: int | None = Field(default=None, ge=0, le=MAX_NEIGHBOR_RADIUS)
    #: P5.2. `None` inherits the KB's setting; `true` re-ranks even on a KB with
    #: no rerank profile (the chat-model fallback), `false` never does.
    rerank: bool | None = None
    explain: bool = False
    #: D3: query transforms to run instead of the KB's own; `[]` for none.
    transforms: list[str] | None = Field(default=None, max_length=5)
    #: D4: pack for a context — a token budget, or the model profile whose
    #: window sets one (`""` for the default). Neither: no budget.
    token_budget: int | None = Field(default=None, ge=1, le=2_000_000)
    budget_profile: str | None = Field(default=None, max_length=200)
    order: Literal["rank", "edges"] = "rank"
    #: D4: the whole corpus when it fits; `null` decides by whether it does.
    full_context: bool | None = None
    #: D5: above 1, a deep search of up to this many rounds.
    max_rounds: int | None = Field(default=None, ge=1, le=5)
    #: F3: more knowledge bases to search with this one, as one ranked list.
    also_search: list[str] = Field(default_factory=list, max_length=9)
    #: G2: search as this end user — what a restricted base would show them.
    principal: str | None = Field(default=None, max_length=500)
    #: 4.5, editors only: `replace` searches with exactly `filters`, without
    #: the KB's own merged back in; `no_floor` with no relevance floor. The
    #: playground's way to test what a setting change would do before saving it.
    filters_mode: Literal["merge", "replace"] = "merge"
    no_floor: bool = False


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
    #: Surrounding context rather than a match (D-K4). `score` is 0 and
    #: means nothing on these — the UI shows them attached to their hit
    #: rather than as results in their own right.
    is_context: bool = False
    #: F3: the knowledge base it came from (a search can cover several).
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
    #: P8.2/B3: what ran short of what was asked, comma-joined
    #: (`dense-only`, `embed_unavailable:keyword`, …), or `None`. The playground
    #: reads it for its notice; it was declared there but never sent until now.
    degraded: str | None = None
    #: D1: each retrieval stage that ran, in order — "why these results".
    stages: list["StageTraceOut"] = Field(default_factory=list)


class StageTraceOut(BaseModel):
    name: str
    duration_ms: float
    input_count: int
    output_count: int
    detail: dict[str, object]


class MatchOut(BaseModel):
    """Whether the search found something that answers the question
    (journey review #1); see `knowledge_match`."""

    strength: Literal["strong", "weak", "unknown"]
    reason: Literal[
        "close_in_meaning", "shares_words", "not_close", "no_shared_words", "unclear", "no_results"
    ]
    #: The closest passage's cosine similarity, when it was measured.
    meaning: float | None = None
    #: The measured floor for this knowledge base's embedding model, if any.
    floor: float | None = None
    #: Share of the question's content words in the top passage, 0 to 1.
    shared_words: float | None = None


class KbSearchResponse(BaseModel):
    chunks: list[SearchChunkOut]
    used: UsedConfigOut
    #: `None` only from a caller that predates it; the endpoint always sets it.
    match: MatchOut | None = None


@knowledge_router.post("/{kb_id}/search")
async def search_kb(
    kb_id: str, body: KbSearchRequest, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> KbSearchResponse:
    """Run a retrieval against a KB and return the ranked chunks (P1.2, D-K10).

    **SEC.** Authz is identical to the sibling KB routes — `require_workspace`
    on the router, and the service scopes every query by `workspace_id`, so a KB
    in another workspace is a 404 rather than a leak (BC3).

    Deliberately **not** wrapped in `<untrusted source="knowledge">` (SEC-F2).
    That wrapping exists to stop retrieved text being read as instructions by a
    model; this response goes to a human in the playground and is rendered as
    data, never fed to a model. Any path that does feed a model — the agent
    tool, the flow node — keeps the wrapping.
    """
    if (body.filters_mode == "replace" or body.no_floor) and not authz.can("write:knowledge"):
        # 4.5: a KB's filters and floor are scoping its owner chose; shedding
        # them is a test of a settings change, so it takes the right to make one.
        raise ApiError(
            403,
            "forbidden",
            "Only someone who can change this knowledge base can search without its"
            " filters or its relevance floor.",
        )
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
            filters_mode=body.filters_mode,
            no_floor=body.no_floor,
        )
    except KnowledgeBaseNotFoundError as error:
        raise ApiError(404, "not_found", f"knowledge base {kb_id} not found") from error
    except KnowledgeBaseUnboundError as error:
        raise ApiError(409, "needs_storage", str(error)) from error
    except KnowledgeBaseDraftError as error:
        raise ApiError(409, "draft", str(error)) from error
    except KnowledgeBaseRestrictedError as error:
        raise ApiError(403, "restricted", str(error)) from error
    except (
        UnknownVectorStoreError,
        UnknownKnowledgeProviderError,
        ConnectionMisconfiguredError,
    ) as error:
        raise ApiError(422, "validation_error", str(error)) from error
    except StoreUnavailableError as error:
        # ADR D1, decision 7: never an empty result — say the store is down.
        raise ApiError(503, "store_unavailable", str(error)) from error
    except EgressPolicyError as error:
        # 3.1: the connection points where this deployment must not go.
        raise ApiError(422, "egress_blocked", str(error)) from error
    except EmbeddingDriftError as error:
        # 2.2: the question would be embedded by another model than the
        # passages were. The message says what to do.
        raise ApiError(409, "embedding_drift", error.error.message) from error
    except KnowledgeProviderError as error:
        raise ApiError(502, "provider_error", str(error)) from error
    verdict = await _match_verdict(deps, ctx.workspace_id, kb_id, body, result, authz)
    return KbSearchResponse(
        match=MatchOut(
            strength=verdict.strength,
            reason=verdict.reason,
            meaning=verdict.meaning,
            floor=verdict.floor,
            shared_words=verdict.shared_words,
        ),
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


async def _match_verdict(
    deps: V1Deps,
    workspace_id: str,
    kb_id: str,
    body: KbSearchRequest,
    result: Any,
    authz: Any,
) -> MatchVerdict:
    """Judge whether `result` answers `body.query` (journey review #1).

    Closeness in meaning comes from the meaning-only list, so a hybrid, keyword
    or re-ranked search asks for its closest passage once more: one query
    embedding and one top-1 search, only on a vector-store KB whose model has
    a measured floor and whose metric is cosine. Never fails the search: a
    probe that errors gives no meaning reading.
    """
    hits = [chunk for chunk in result.chunks if not chunk.is_context]
    top = hits[0] if hits else None
    async with _tx(deps, workspace_id) as conn:
        kb = (
            await conn.execute(
                text(
                    "SELECT embed_model, distance_metric, backing FROM knowledge_bases"
                    " WHERE id = :kb"
                ),
                {"kb": kb_id},
            )
        ).first()
    floor = meaning_floor(str(kb.embed_model or "")) if kb is not None else None
    meaning: float | None = None
    if (
        top is not None
        and floor is not None
        and kb is not None
        and str(kb.backing) == "vector_store"
        and str(kb.distance_metric) == "cosine"
    ):
        if result.used.mode == "dense" and not result.used.reranked:
            meaning = float(top.score)
        else:
            try:
                probe = await _retrieval_service(deps).search(
                    workspace_id,
                    kb_id,
                    body.query,
                    k=1,
                    mode="dense",
                    filters=dict(body.filters) if body.filters else None,
                    filters_mode=body.filters_mode,
                    no_floor=authz.can("write:knowledge"),
                    neighbor_radius=0,
                    rerank=False,
                    transforms=[],
                    principal=body.principal,
                )
                closest = [chunk for chunk in probe.chunks if not chunk.is_context]
                meaning = float(closest[0].score) if closest else None
            except Exception:  # the verdict is enrichment; never fail a search over it
                _log.debug("meaning probe failed for %s", kb_id, exc_info=True)
    return judge(
        question=body.query,
        top_passage=top.text if top is not None else None,
        meaning=meaning,
        floor=floor,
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


@knowledge_router.post("/{kb_id}/golden-set", dependencies=[NotAttached])
async def draft_golden_set(
    kb_id: str, body: GoldenSetRequest, ctx: WorkspaceDep, deps: DepsDep
) -> GoldenSetOut:
    """G1: draft eval cases from this KB — a question per sampled passage, each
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


class KbAnswerRequest(KbSearchRequest):
    """4.6: a search, then an answer written from what it found."""

    #: The chat model profile to answer with; `""` for the workspace default.
    profile: str = Field(default="", max_length=200)
    #: 4.8: answer as this agent would instead: its persona, instructions and
    #: model, from the same passages. Its tools are not run. Wins over `profile`.
    agent_id: str | None = None


class AnswerCitationOut(BaseModel):
    #: The `[n]` the answer uses: the passage's place in the numbered context,
    #: which is how an agent is shown them.
    n: int
    chunk_id: str
    document_id: str
    document_title: str
    text: str


class KbAnswerOut(BaseModel):
    answer: str
    #: The passages the answer cites, in the order of their numbers.
    citations: list[AnswerCitationOut]
    #: Every passage the model was given, numbered from 1.
    passages: int
    search: KbSearchResponse
    #: 4.8: the agent that answered, `None` when a model answered directly.
    agent_name: str | None = None


_ANSWER_SYSTEM = (
    "Answer the question using only the numbered passages. After each statement,"
    " cite the passages it rests on as [n]. If the passages do not answer the"
    " question, say so plainly instead of guessing."
)
_CITATION = re.compile(r"\[(\d+)\]")


@knowledge_router.get("/{kb_id}/attached/points")
async def browse_attached_points(
    kb_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    cursor: str | None = None,
    limit: int = 50,
) -> AttachedPointPage:
    """Phase 6 (ADR D3): an attached base's points, a page at a time, read
    through its mapping: the chunk browser for a collection Tamtree does not
    keep documents for."""
    return await browse_attached(deps, ctx.workspace_id, kb_id, cursor=cursor, limit=limit)


@knowledge_router.post("/{kb_id}/answer")
async def answer_kb(
    kb_id: str, body: KbAnswerRequest, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> KbAnswerOut:
    """4.6: what an agent would answer from this search. The same search the
    Test tab runs, its passages numbered as an agent sees them and wrapped as
    untrusted (SEC-F2), then one completion with the chosen model, ledgered as
    this knowledge base's query spend. Editors only: it spends model tokens."""
    search = await search_kb(
        kb_id,
        KbSearchRequest.model_validate(body.model_dump(exclude={"profile", "agent_id"})),
        ctx,
        deps,
        authz,
    )
    from tamtree_ai.prompt import wrap_untrusted

    numbered = list(search.chunks)
    if not numbered:
        return KbAnswerOut(
            answer="Nothing matched this question, so there is nothing to answer from.",
            citations=[],
            passages=0,
            search=search,
        )
    context = "\n\n".join(
        f"[{n}] {chunk.document_title or 'Untitled'}\n{chunk.text}"
        for n, chunk in enumerate(numbered, start=1)
    )
    prompt = f"Question: {body.query}\n\n{wrap_untrusted(context, source='knowledge')}"
    model = _retrieval_service(deps).model_context(ctx.workspace_id, kb_id)
    profile, system, agent_name = body.profile, _ANSWER_SYSTEM, None
    if body.agent_id:
        # 4.8: the agent's own voice and model over the same passages.
        from tamtree_server.agentresolver import PostgresAgentResolver

        try:
            uuid.UUID(body.agent_id)
        except ValueError as error:
            raise ApiError(404, "not_found", f"agent {body.agent_id} not found") from error
        async with _tx(deps, ctx.workspace_id) as conn:
            agent_name = (
                await conn.execute(
                    text("SELECT name FROM agents WHERE id = CAST(:id AS uuid)"),
                    {"id": body.agent_id},
                )
            ).scalar()
        agent = (
            await PostgresAgentResolver(deps.db).resolve_agent(ctx.workspace_id, body.agent_id)
            if agent_name is not None
            else None
        )
        if agent is None:
            raise ApiError(404, "not_found", f"agent {body.agent_id} not found")
        profile = str(agent.get("model_profile") or "")
        voice = "\n\n".join(
            part
            for part in (str(agent.get("persona") or ""), str(agent.get("instructions") or ""))
            if part
        )
        system = f"{voice}\n\n{_ANSWER_SYSTEM}" if voice else _ANSWER_SYSTEM
    try:
        answer = await model.complete(prompt, profile=profile, system=system)
    except RuntimeError as error:
        raise ApiError(422, "validation_error", str(error)) from error
    except Exception as error:  # the provider's own error, in its words
        raise ApiError(502, "provider_error", f"The model didn't answer: {error}") from error
    cited = sorted({int(n) for n in _CITATION.findall(answer) if 1 <= int(n) <= len(numbered)})
    return KbAnswerOut(
        answer=answer,
        citations=[
            AnswerCitationOut(
                n=n,
                chunk_id=numbered[n - 1].id,
                document_id=numbered[n - 1].document_id,
                document_title=numbered[n - 1].document_title,
                text=numbered[n - 1].text,
            )
            for n in cited
        ],
        passages=len(numbered),
        search=search,
        agent_name=agent_name,
    )


class TestQuestionIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    expected_document_id: str | None = None


class TestQuestionOut(BaseModel):
    id: str
    question: str
    expected_document_id: str | None
    #: The expected document's name, `""` when it was deleted since.
    expected_document_title: str
    created_at: datetime


class TestQuestionPage(BaseModel):
    items: list[TestQuestionOut]


class TestRunConfig(BaseModel):
    """One configuration to run the set with: a label, and whichever search
    settings it changes. Anything left out is the knowledge base's own."""

    label: str = Field(default="As configured", max_length=80)
    mode: str | None = Field(default=None, pattern="^(hybrid|dense|keyword)$")
    k: int | None = Field(default=None, ge=MIN_K, le=MAX_K)
    alpha: float | None = Field(default=None, ge=0, le=1)
    rerank: bool | None = None
    threshold: float | None = None
    no_floor: bool = False


class TestRunIn(BaseModel):
    #: One configuration, or two to compare side by side.
    configs: list[TestRunConfig] = Field(
        default_factory=lambda: [TestRunConfig()], min_length=1, max_length=2
    )


class TestResultOut(BaseModel):
    question_id: str
    #: Where the expected document's first passage came, from 1; `None` when
    #: it did not come back at all.
    rank: int | None
    #: Journey review #1: whether the search found a strong match at all. A
    #: weak one fails the question even when the expected document came back,
    #: since an agent given only weak passages is likely to guess.
    match: Literal["strong", "weak", "unknown"] = "unknown"


class TestRunOut(BaseModel):
    label: str
    k: int
    #: Questions that name an expected document; the others are not scored.
    scored: int
    #: The expected document was the top result.
    hit_rate: float | None
    #: The expected document was in the top `k`.
    recall_at_k: float | None
    results: list[TestResultOut]


class TestRunPage(BaseModel):
    runs: list[TestRunOut]


_TEST_QUESTIONS_MAX = 50

_TEST_QUESTION_SELECT = (
    "SELECT q.id, q.question, q.expected_document_id, q.created_at,"
    " coalesce(nullif(d.title, ''), d.uri, '') AS expected_document_title"
    " FROM kb_test_questions q LEFT JOIN kb_documents d ON d.id = q.expected_document_id"
)


def _test_question_out(row: Any) -> TestQuestionOut:
    return TestQuestionOut(
        id=str(row.id),
        question=str(row.question),
        expected_document_id=(
            str(row.expected_document_id) if row.expected_document_id is not None else None
        ),
        expected_document_title=str(row.expected_document_title or ""),
        created_at=row.created_at,
    )


@knowledge_router.get("/{kb_id}/test-questions")
async def list_test_questions(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> TestQuestionPage:
    """4.7: the questions this knowledge base should keep answering."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _kb_exists(conn, kb_id)
        rows = (
            await conn.execute(
                text(f"{_TEST_QUESTION_SELECT} WHERE q.kb_id = :kb ORDER BY q.created_at"),
                {"kb": kb_id},
            )
        ).all()
    return TestQuestionPage(items=[_test_question_out(row) for row in rows])


@knowledge_router.post("/{kb_id}/test-questions", status_code=201)
async def add_test_question(
    kb_id: str, body: TestQuestionIn, ctx: WorkspaceDep, deps: DepsDep
) -> TestQuestionOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        await _kb_exists(conn, kb_id)
        held = (
            await conn.execute(
                text("SELECT count(*) FROM kb_test_questions WHERE kb_id = :kb"), {"kb": kb_id}
            )
        ).scalar_one()
        if int(held) >= _TEST_QUESTIONS_MAX:
            raise ApiError(
                409,
                "conflict",
                f"a knowledge base keeps at most {_TEST_QUESTIONS_MAX} test questions",
            )
        if body.expected_document_id is not None:
            found = (
                await conn.execute(
                    text("SELECT 1 FROM kb_documents WHERE id = :id AND kb_id = :kb"),
                    {"id": body.expected_document_id, "kb": kb_id},
                )
            ).first()
            if found is None:
                raise ApiError(
                    422, "validation_error", "the expected document is not in this knowledge base"
                )
        created = (
            await conn.execute(
                text(
                    "INSERT INTO kb_test_questions (workspace_id, kb_id, question,"
                    " expected_document_id) VALUES (:ws, :kb, :question, :doc) RETURNING id"
                ),
                {
                    "ws": ctx.workspace_id,
                    "kb": kb_id,
                    "question": body.question.strip(),
                    "doc": body.expected_document_id,
                },
            )
        ).scalar_one()
        row = (
            await conn.execute(text(f"{_TEST_QUESTION_SELECT} WHERE q.id = :id"), {"id": created})
        ).one()
    return _test_question_out(row)


@knowledge_router.delete(
    "/{kb_id}/test-questions/{question_id}", status_code=204, response_class=Response
)
async def delete_test_question(
    kb_id: str, question_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        gone = (
            await conn.execute(
                text("DELETE FROM kb_test_questions WHERE id = :id AND kb_id = :kb RETURNING id"),
                {"id": question_id, "kb": kb_id},
            )
        ).first()
    if gone is None:
        raise ApiError(404, "not_found", f"test question {question_id} not found")
    return Response(status_code=204)


@knowledge_router.post("/{kb_id}/test-questions/run")
async def run_test_questions(
    kb_id: str, body: TestRunIn, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> TestRunPage:
    """4.7: search every saved question with one configuration, or two side
    by side, and say how often the expected document came back first (hit
    rate) and anywhere in the top k (recall@k). The same search the Test tab
    runs, so each question costs one query embedding per configuration."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _kb_exists(conn, kb_id)
        questions = (
            await conn.execute(
                text(f"{_TEST_QUESTION_SELECT} WHERE q.kb_id = :kb ORDER BY q.created_at"),
                {"kb": kb_id},
            )
        ).all()
    runs: list[TestRunOut] = []
    for config in body.configs:
        results: list[TestResultOut] = []
        k = config.k or MAX_K
        for row in questions:
            if row.expected_document_id is None:
                continue
            found = await search_kb(
                kb_id,
                KbSearchRequest(
                    query=str(row.question),
                    k=config.k,
                    mode=config.mode,
                    alpha=config.alpha,
                    rerank=config.rerank,
                    threshold=config.threshold,
                    no_floor=config.no_floor,
                ),
                ctx,
                deps,
                authz,
            )
            k = found.used.k
            hits = [chunk for chunk in found.chunks if not chunk.is_context]
            rank = next(
                (
                    place
                    for place, chunk in enumerate(hits, start=1)
                    if chunk.document_id == str(row.expected_document_id)
                ),
                None,
            )
            results.append(
                TestResultOut(
                    question_id=str(row.id),
                    rank=rank,
                    match=found.match.strength if found.match is not None else "unknown",
                )
            )
        scored = len(results)
        passed = [r for r in results if r.match != "weak"]
        runs.append(
            TestRunOut(
                label=config.label,
                k=k,
                scored=scored,
                hit_rate=(sum(r.rank == 1 for r in passed) / scored) if scored else None,
                recall_at_k=(sum(r.rank is not None and r.rank <= k for r in passed) / scored)
                if scored
                else None,
                results=results,
            )
        )
    return TestRunPage(runs=runs)


def _retrieval_service(deps: V1Deps) -> KnowledgeRetrievalService:
    """Build the shared retrieval service from request deps.

    The model resolver is constructed per request rather than held on `V1Deps`,
    matching how `memories_api` and `studio` reach one: it is a thin wrapper
    over the same engine, and adding a field to `V1Deps` would make every test
    that composes one care about embeddings.
    """
    from tamtree_server.modelresolver import PostgresModelResolver

    if deps.crypto is None:
        raise ApiError(500, "internal", "credential crypto unavailable")
    return KnowledgeRetrievalService(
        engine=deps.db,
        registry=deps.registry,
        models=PostgresModelResolver(deps.db, deps.crypto),
    )


# -- metadata keys (P4.2) ------------------------------------------------------

_KEYS_LIMIT = 200


class MetadataKeyOut(BaseModel):
    name: str
    #: Always empty since knowledge-plugins A4 (ADR D1): values are knowledge
    #: content and stay in the customer's store. Kept so the response shape
    #: does not change under the Studio value box, which already handles empty.
    sample_values: list[str]


class MetadataKeysOut(BaseModel):
    keys: list[MetadataKeyOut]


@knowledge_router.get("/{kb_id}/metadata-keys")
async def list_metadata_keys(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> MetadataKeysOut:
    """What this KB's chunks can be filtered on (P4.2).

    Read from what was actually written rather than from a declared schema,
    because there is no declared schema: keys arrive from the document's
    structure (P3.1's `headings_path`, `page`), from the document row (P3.3's
    `title`, `tags`), and from a field map (P4.1).

    knowledge-plugins A4 (ADR D1): read off `kb_documents.metadata_keys`, which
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
            # Names only (ADR D1): a value is knowledge content and lives only in
            # the customer's store, so there is nothing here to sample.
            MetadataKeyOut(name=str(row.name), sample_values=[])
            for row in rows
        ]
    )


# -- workflow provenance (P9.3) ------------------------------------------------


#: How many recent indexing runs the KB detail page lists. A KB fed on a
#: schedule accumulates one per tick, and the question the panel answers is "is
#: the pipeline still working, and what did the last few do" — which a page of
#: ten answers and a page of a hundred buries.
_INDEXING_RUNS_LIMIT = 10


class IndexingRunOut(BaseModel):
    """One pipeline run that wrote into this knowledge base (P9.3)."""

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
    """The pipeline runs that fed this knowledge base, newest first (P9.3).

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
    """Which record fields to search on, and which to keep as filters (P4.1).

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
#: else is an *extension* kind — a declarative source (P7.2) or a plugin's — and
#: is validated by resolving it rather than by being listed here, which is what
#: keeps adding a source a matter of installing one (BC5).
_BUILTIN_SOURCE_KINDS = ("upload", "url", "crawl", "local_volume")


class DocumentCreate(BaseModel):
    #: Not a `Literal` since P7.2: a declarative source's kind is whatever its
    #: author named it, so an enum here would mean core had to ship a release
    #: per source — precisely the coupling the declarative tier exists to remove.
    #: Unknown kinds are refused by resolution, with a 422 naming what is served.
    source_kind: str = Field(min_length=1, max_length=100)
    url: str | None = None  # url and crawl kinds
    text: str | None = None  # upload kind — inline text
    content_base64: str | None = None  # upload kind — binary
    #: H1: upload kind — a file already in Assets (the wizard's `knowledge`
    #: folder). Its bytes, name and type are read from the asset; the asset
    #: itself is left to its own expiry.
    asset_id: str | None = None
    filename: str = ""
    mime_type: str = "text/plain"
    #: P3.3. Left blank, ingest extracts one from the content (first heading,
    #: else filename, else the URI's last segment) — so setting it here is an
    #: override, and an override is never quietly replaced by extraction.
    title: str = Field(default="", max_length=300)
    tags: list[str] = Field(default_factory=list)
    #: P4.1: which record fields are searched on and which are filterable, for a
    #: CSV/JSON(L) document. Absent — the default — indexes the file as prose,
    #: which is what every document created before P4.1 does.
    field_map: FieldMapIn | None = None
    #: P6.2 (D-K7) DOM scoping, for `url` and `crawl`. A crawl passes both down
    #: to every page it discovers, which is the only way a whole site can be
    #: indexed without its navigation appearing in every chunk.
    content_selector: str = Field(default="", max_length=300)
    exclude_selectors: list[str] = Field(default_factory=list)
    #: `crawl` only. Clamped rather than rejected server-side (the P2.1
    #: convention) — every value in range is servable.
    max_pages: int | None = Field(default=None, ge=1, le=MAX_CRAWL_PAGES)
    use_sitemap: bool = True
    #: P7.1 (D-K8) `local_volume` only: an absolute path on the server, and
    #: which files under it to index. Whether the path is *readable* is not a
    #: question this model can answer — it depends on the roots the deployment
    #: configured — so it is checked by the source itself at create time.
    path: str = Field(default="", max_length=1024)
    glob: str = Field(default="", max_length=300)
    mime_allowlist: list[str] = Field(default_factory=list)
    #: P7.2: what an *extension* source's own params are set to — the values the
    #: studio collected by rendering `manifest.params`. Opaque here on purpose:
    #: core validates that the source exists and lets the source validate the
    #: rest, because a key core recognised would be a key core had to know about.
    config: dict[str, Any] = Field(default_factory=dict)
    #: The credential the user bound to this document's source, for a source that
    #: declares one. Stored in `source_config` because that is where the binding
    #: lives; the ingest resolves it through `IngestContext.credential`.
    credential_id: str = Field(default="", max_length=100)
    #: Knowledge indexing 1.6, uploads only: what to do when this knowledge base
    #: already has a document with the same bytes. `ask` (the default) refuses
    #: with 409 `duplicate`, naming the document; `replace` refreshes that
    #: document — same id, this upload's name and tags — and re-indexes it;
    #: `keep_both` adds a second document anyway.
    on_duplicate: Literal["ask", "replace", "keep_both"] = "ask"


class DocumentPatch(BaseModel):
    """Editable document fields (P3.3). Omitted fields are left unchanged;
    an empty `title` is a real value meaning "go back to the extracted
    one on the next ingest", so it is not treated as an omission."""

    title: str | None = Field(default=None, max_length=300)
    tags: list[str] | None = None


class DocumentProgress(BaseModel):
    """Knowledge indexing 4.2: how far a document's ingest has got, for Studio's
    "1,200 / 3,400 passages" and "started 2 min ago". Best-effort, reported by
    the pipeline as it runs; each field is absent until it has been reported."""

    started_at: datetime | None = None
    pieces_done: int | None = None
    pieces_total: int | None = None
    #: When the document last finished indexing — not `updated_at`, which a
    #: retag moves too.
    finished_at: datetime | None = None


class DocumentOut(BaseModel):
    id: str
    kb_id: str
    source_kind: str
    uri: str
    title: str
    tags: list[str]
    mime_type: str
    status: str
    #: P6.3 (D-K6): how far a document currently is through its ingest
    #: (`fetching|parsing|embedding|indexing`, or whatever a source reported).
    #: Empty when nothing is running — and **best-effort by contract**, so a
    #: stale or empty value while `status` is `ingesting` is normal, not a bug.
    ingest_stage: str
    error: str
    chunk_count: int
    #: P6.2: an advisory note from the last ingest — the document is `ready`,
    #: but not the way it was asked for (a DOM selector that matched nothing,
    #: say). Empty when there is nothing to say. Distinct from `error`, which
    #: means the document has no usable content at all.
    warning: str
    #: P6.2: the crawl (or other discovery source) that found this document.
    #: `None` for a top-level one. Surfaced so the documents table can show a
    #: site's pages under the crawl that produced them instead of as ~25
    #: unexplained sibling rows.
    parent_document_id: str | None
    #: P3.4 / D-H1: the declarative source-spec version this document's last
    #: ingest resolved. `None` for code-tier and built-in sources, which have
    #: no spec version to record — surfaced beside `embed_model` so "why did
    #: this document change?" has one answer shape.
    source_version: int | None
    #: P9.3: the run that wrote this document, for a `source_kind='workflow'`
    #: one. `None` everywhere else. Lifted out of `source_config` rather than
    #: returning that column wholesale, because a source's config holds its
    #: credentials binding and its vendor params and a documents *list* has no
    #: business carrying either — this is the one key the table renders.
    run_id: str | None
    created_at: datetime
    updated_at: datetime
    #: knowledge-plugins H4: the asset an upload came from, lifted out of
    #: `source_config` like `run_id`. While that asset is live in Assets, a
    #: re-ingest reads the file from it instead of asking for a re-upload.
    asset_id: str | None = None
    #: 4.2: what the current or last ingest reported about itself.
    progress: DocumentProgress = Field(default_factory=lambda: DocumentProgress())
    #: 2.3: added during a rebuild, so searchable once it swaps, not before.
    searchable_after_rebuild: bool = False


class DocumentPage(BaseModel):
    items: list[DocumentOut]
    #: R13: set when `limit` cut the page short; pass it back as `cursor`.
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
        progress=_document_progress(r),
        searchable_after_rebuild=bool(getattr(r, "after_rebuild", False)),
    )


def _document_progress(row: object) -> DocumentProgress:
    raw = getattr(row, "ingest_progress", None)
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, dict):
        return DocumentProgress()
    try:
        return DocumentProgress.model_validate(raw)
    except ValidationError:  # best-effort data: show nothing rather than fail the list
        return DocumentProgress()


def _source_asset_id(row: object) -> str | None:
    """H4: the asset an upload document was made from, or None."""
    config = getattr(row, "source_config", None)
    if isinstance(config, str):
        config = json.loads(config)
    value = config.get("asset_id") if isinstance(config, dict) else None
    return str(value) if value else None


def _workflow_run_id(row: object) -> str | None:
    """The run behind a workflow-written document (P9.1's `source_config`).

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
    " ingest_progress, created_at, updated_at,"
    # 2.3: added while a rebuild runs, so only in the generation being built.
    " EXISTS (SELECT 1 FROM kb_index_generations g WHERE g.id = kb_documents.generation_id"
    "  AND g.state = 'building' AND kb_documents.created_at >= g.started_at) AS after_rebuild"
    " FROM kb_documents"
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
    from tamtree_nodes.chunking import field_map_from_config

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
    await start_ingest(deps.temporal_system, workspace_id, document_id)


async def _delete_objects(deps: V1Deps, keys: list[str]) -> None:
    """Delete stored files after their rows are gone. Best-effort: the rows
    are the record, and a file that outlives them is logged, not fatal."""
    if deps.object_store is None:
        return
    for key in keys:
        try:
            await deps.object_store.delete(key)
        except Exception:  # the document is gone either way
            _log.warning("could not delete stored file %s", key, exc_info=True)


async def _cancel_ingests(deps: V1Deps, document_ids: list[str]) -> None:
    """Ask each document's in-flight ingest to stop. Best-effort: most have
    none, and a delete must not fail because Temporal is away."""
    if deps.temporal_system is None:
        return
    from tamtree_engine.models import ingest_workflow_id

    for document_id in document_ids:
        try:
            await deps.temporal_system.get_workflow_handle(ingest_workflow_id(document_id)).cancel()
        except Exception:  # not running, already closed, or Temporal unreachable
            _log.debug("no ingest to cancel for document %s", document_id, exc_info=True)


async def start_ingest(temporal_system: Any, workspace_id: str, document_id: str) -> None:
    """Start the document's one ingest, or ask the one in flight to go again
    (knowledge indexing 1.2).

    A plain start under `ingest_workflow_id` that refuses to share the id
    (`FAIL`). Refused means a pass is running, so that run is signalled to read
    the document once more before it records anything: two clicks are one
    ingest and one set of chunks. Not signal-with-start, which would deliver the
    signal to a run it had just started too, and make it go round twice. If the
    running pass ends between the refusal and the signal, the start is tried
    once more."""
    from tamtree_engine.models import (
        KB_INGEST_RERUN_SIGNAL,
        KbIngestInput,
        ingest_workflow_id,
    )
    from tamtree_engine.runtime import TQ_HEAVY
    from tamtree_engine.workflows import KbIngestWorkflow
    from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
    from temporalio.exceptions import WorkflowAlreadyStartedError
    from temporalio.service import RPCError, RPCStatusCode

    workflow_id = ingest_workflow_id(document_id)
    for _attempt in range(2):
        try:
            await temporal_system.start_workflow(
                KbIngestWorkflow.run,
                KbIngestInput(workspace_id=workspace_id, document_id=document_id),
                id=workflow_id,
                task_queue=TQ_HEAVY,
                id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
                id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
            )
            return
        except WorkflowAlreadyStartedError:
            try:
                await temporal_system.get_workflow_handle(workflow_id).signal(
                    KB_INGEST_RERUN_SIGNAL
                )
                return
            except RPCError as error:
                if error.status != RPCStatusCode.NOT_FOUND:
                    raise
                # It finished in between: start afresh.
    _log.warning("could not start or signal the ingest for document %s", document_id)


class DocumentDetailOut(DocumentOut):
    """Knowledge indexing 4.3: one document for the document drawer — the row,
    plus what it was read from and which metadata keys its passages carry."""

    #: The source settings, minus what is internal: where Tamtree keeps the
    #: file, the content hash, and the credential binding.
    source: dict[str, Any]
    metadata_keys: list[str]


class ChunkOut(BaseModel):
    id: str
    ord: int
    text: str
    metadata: dict[str, Any]


class ChunkPage(BaseModel):
    """One page of a document's passages, in order. `next_offset` is where
    the next page starts, or `None` at the end."""

    items: list[ChunkOut]
    next_offset: int | None = None


#: Source-config keys that are Tamtree's own bookkeeping, never shown.
_INTERNAL_SOURCE_KEYS = frozenset({"content_ref", "sha256", "credential_id", "asset_id"})
#: 4.3: passages per page in the drawer, and the most one request may ask for.
_CHUNK_PAGE_DEFAULT = 50
_CHUNK_PAGE_MAX = 200


@knowledge_router.get("/{kb_id}/documents/{document_id}")
async def get_document(
    kb_id: str, document_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> DocumentDetailOut:
    """Knowledge indexing 4.3: one document, for the document drawer."""
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(f"{_DOC_SELECT} WHERE id = :id AND kb_id = :kb"),
                {"id": document_id, "kb": kb_id},
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"document {document_id} not found")
        keys = (
            await conn.execute(
                text("SELECT metadata_keys FROM kb_documents WHERE id = :id"),
                {"id": document_id},
            )
        ).scalar()
    base = _document_out(row)
    source = {
        key: value
        for key, value in _as_dict(row.source_config).items()
        if key not in _INTERNAL_SOURCE_KEYS
    }
    return DocumentDetailOut(
        **base.model_dump(),
        source=source,
        metadata_keys=sorted(keys or []),
    )


@knowledge_router.get("/{kb_id}/documents/{document_id}/chunks")
async def list_document_chunks(
    kb_id: str,
    document_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=_CHUNK_PAGE_DEFAULT, ge=1, le=_CHUNK_PAGE_MAX),
) -> ChunkPage:
    """Knowledge indexing 4.3: what was indexed from one document, in order.

    Read from the store through `iter_chunks` (3.5a) and never kept here, so
    ADR 0032 holds: Tamtree stores no knowledge content. One document at a
    time, paged by position, because a store can only stream in order — there
    is no KB-wide listing. A store that cannot read back (no `ChunkIterable`)
    or a provider-backed base is a 409 that says so."""
    async with _tx(deps, ctx.workspace_id) as conn:
        found = (
            await conn.execute(
                text(
                    # 2.2: read from the generation that holds the document; a
                    # document added mid-rebuild is only in the building one.
                    "SELECT g.generation, g.connection_id FROM kb_documents d"
                    " LEFT JOIN kb_index_generations g ON g.id = d.generation_id"
                    " WHERE d.id = :id AND d.kb_id = :kb"
                ),
                {"id": document_id, "kb": kb_id},
            )
        ).first()
        if found is None:
            raise ApiError(404, "not_found", f"document {document_id} not found")
        holder = await active_generation(conn, kb_id)
        generation = (
            int(found.generation)
            if found.generation is not None
            else (holder.generation if holder is not None else 0)
        )
        kb = (
            await conn.execute(
                text(
                    "SELECT backing, vector_store, vector_store_connection_id"
                    " FROM knowledge_bases WHERE id = :kb"
                ),
                {"kb": kb_id},
            )
        ).one()
        if kb.backing != "vector_store":
            raise ApiError(
                409,
                "chunks_unavailable",
                "This knowledge base's passages live in its provider, which Tamtree cannot list.",
            )
        try:
            adapter = await resolve_kb_adapter(
                conn,
                deps.registry,
                workspace_id=ctx.workspace_id,
                vector_store=str(kb.vector_store or ""),
                connection_id=(
                    str(found.connection_id)
                    if found.connection_id is not None
                    else str(kb.vector_store_connection_id)
                    if kb.vector_store_connection_id is not None
                    else None
                ),
            )
        except EgressPolicyError as error:
            raise ApiError(422, "egress_blocked", str(error)) from error
    if not isinstance(adapter, ChunkIterable):
        raise ApiError(
            409,
            "chunks_unavailable",
            "This knowledge base's vector store cannot read its passages back.",
        )
    items: list[ChunkOut] = []
    position = 0
    more = False
    try:
        async for chunk in adapter.iter_chunks(
            ctx.workspace_id, index_key(kb_id, generation), document_id=document_id
        ):
            if position >= offset + limit:
                more = True
                break
            if position >= offset:
                items.append(
                    ChunkOut(
                        id=chunk.id,
                        ord=chunk.ord,
                        text=chunk.text,
                        metadata=dict(chunk.metadata),
                    )
                )
            position += 1
    except StoreUnavailableError as error:
        raise ApiError(503, "store_unavailable", str(error)) from error
    return ChunkPage(items=items, next_offset=offset + limit if more else None)


@knowledge_router.get("/{kb_id}/documents")
async def list_documents(
    kb_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    limit: PageLimit = None,
    cursor: str | None = None,
) -> DocumentPage:
    """Newest first. R13: `limit` pages it (keyset on created_at, id)."""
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
    None)` — which is the shape P6.1 used for `re_syncable` and for the same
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


@knowledge_router.post("/{kb_id}/documents", status_code=201, dependencies=[NotAttached])
async def create_document(
    kb_id: str, body: DocumentCreate, ctx: WorkspaceDep, deps: DepsDep
) -> DocumentOut:
    await _require_storage_for_documents(deps, ctx.workspace_id, kb_id)
    if body.source_kind in ("url", "crawl"):
        if not body.url:
            raise ApiError(
                422, "validation_error", f"url is required for a {body.source_kind} document"
            )
        source_config: dict[str, object] = {"url": body.url}
        # P6.2: written only when set, so an absent key and an empty one stay
        # distinguishable — the config fingerprint hashes this dict, and
        # `{"content_selector": ""}` is not the same claim as no selector.
        selector = body.content_selector.strip()
        if selector:
            source_config["content_selector"] = selector
        # Deferred: `tamtree_nodes` is a plugin package and this module is on
        # the `create_app` import path (§20.1 boots the API without it).
        from tamtree_nodes.knowledge import normalize_exclude_selectors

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
        # P7.2 (D-K9): an extension source — declarative or a plugin's. Core
        # builds no config for it and validates none of its keys: the params are
        # the ones its own manifest declared, and a key core recognised here
        # would be a key core had to know about, which is the coupling BC5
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
        # 1.6: refused here, with a reason, rather than failing at ingest — or,
        # worse, indexing an image as replacement characters.
        upload_mime = _validated_upload(data, filename, upload_mime)
        sha256 = hashlib.sha256(data).hexdigest()
        duplicate = await _duplicate_of(deps, ctx.workspace_id, kb_id, sha256)
        if duplicate is not None and body.on_duplicate == "ask":
            raise ApiError(
                409,
                "duplicate",
                f"This knowledge base already has this file, as “{duplicate['label']}”.",
                detail={"document_id": duplicate["id"], "choices": ["replace", "keep_both"]},
            )
        if duplicate is not None and body.on_duplicate == "replace":
            return await _replace_duplicate(deps, ctx.workspace_id, kb_id, duplicate["id"], body)
        # A copy, not a reference to the asset's bytes: the asset keeps its own
        # clock in the library, and this copy is the document's original (1.5).
        content_ref = f"kb/{ctx.workspace_id}/{kb_id}/{uuid7()}"
        await deps.object_store.put_bytes(content_ref, data)
        source_config = {
            "content_ref": content_ref,
            "mime_type": upload_mime,
            "filename": filename,
            "sha256": sha256,
        }
        # H4: remembered, so a re-ingest can read the file from Assets again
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


# -- structured preview (P4.1) -------------------------------------------------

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


class SplitPreviewIn(BaseModel):
    """4.4: what to split, and how. A document of the KB whose original is
    kept (an upload), or a sample sent with the request. Settings left out are
    the KB's own, so an untouched preview shows what the next ingest does."""

    document_id: str | None = None
    text: str | None = None
    content_base64: str | None = None
    filename: str = Field(default="", max_length=500)
    mime_type: str = Field(default="text/plain", max_length=200)
    chunk_strategy: str | None = Field(default=None, pattern=_STRATEGY_PATTERN)
    chunk_target_tokens: int | None = Field(default=None, ge=64, le=4000)
    chunk_overlap_pct: int | None = Field(default=None, ge=0, le=50)


class SplitPieceOut(BaseModel):
    ord: int
    text: str
    tokens: int
    headings_path: list[str] = Field(default_factory=list)
    page: int | None = None


class SplitPreviewOut(BaseModel):
    #: The first `_SPLIT_PREVIEW_MAX` pieces; `total_pieces` counts them all.
    pieces: list[SplitPieceOut]
    total_pieces: int
    total_tokens: int
    strategy: str
    target_tokens: int
    overlap_pct: int
    warnings: list[str] = Field(default_factory=list)


_SPLIT_PREVIEW_MAX = 100


@knowledge_router.post("/{kb_id}/split-preview", dependencies=[NotAttached])
async def split_preview(
    kb_id: str, body: SplitPreviewIn, ctx: WorkspaceDep, deps: DepsDep
) -> SplitPreviewOut:
    """4.4: how a document would be cut into pieces — parse and split, with
    no embedding, nothing stored and nothing sent to a model — so a splitting
    change can be seen before a rebuild applies it to everything.

    The built-in parser and splitter, which is what every KB without a
    pipeline plugin uses; a KB with its own says so in `warnings`. Editors
    only, like the add-document preview."""
    from tamtree_nodes.chunking import (
        DocumentTooLargeError,
        chunk_document,
        count_tokens,
        parse_blocks,
    )

    async with _tx(deps, ctx.workspace_id) as conn:
        kb = (
            await conn.execute(
                text(
                    "SELECT chunk_strategy, chunk_target_tokens, chunk_overlap_pct, pipeline"
                    " FROM knowledge_bases WHERE id = :kb"
                ),
                {"kb": kb_id},
            )
        ).first()
        if kb is None:
            raise ApiError(404, "not_found", f"knowledge base {kb_id} not found")
        document = None
        if body.document_id is not None:
            document = (
                await conn.execute(
                    text(
                        "SELECT source_kind, source_config, mime_type FROM kb_documents"
                        " WHERE id = :id AND kb_id = :kb"
                    ),
                    {"id": body.document_id, "kb": kb_id},
                )
            ).first()
            if document is None:
                raise ApiError(404, "not_found", f"document {body.document_id} not found")

    if document is not None:
        content_ref = _as_dict(document.source_config).get("content_ref")
        if str(document.source_kind) != "upload" or not content_ref or deps.object_store is None:
            raise ApiError(
                409,
                "preview_unavailable",
                "Only an uploaded file can be read back for a preview. Choose a sample file"
                " instead.",
            )
        try:
            kept = await deps.object_store.get_bytes(str(content_ref))
        except Exception as error:  # the store failed: say so, do not 500
            raise ApiError(
                409, "preview_unavailable", "This document's file couldn't be read."
            ) from error
        if kept is None:
            raise ApiError(409, "preview_unavailable", "This document's file is no longer kept.")
        data = kept
        mime_type = str(document.mime_type or "text/plain")
    elif body.text is not None or body.content_base64 is not None:
        data = _upload_bytes(
            DocumentCreate(source_kind="upload", text=body.text, content_base64=body.content_base64)
        )
        mime_type = body.mime_type
    else:
        raise ApiError(422, "validation_error", "choose a document or send a sample to split")
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ApiError(413, "too_large", "That file is larger than a document may be.")

    strategy = body.chunk_strategy or str(kb.chunk_strategy)
    target = body.chunk_target_tokens or int(kb.chunk_target_tokens)
    overlap = (
        body.chunk_overlap_pct if body.chunk_overlap_pct is not None else int(kb.chunk_overlap_pct)
    )
    warnings: list[str] = []
    pipeline = _as_dict(kb.pipeline) if kb.pipeline is not None else {}
    if pipeline.get("parser") or pipeline.get("chunker"):
        warnings.append(
            "This knowledge base reads or splits documents with its own pipeline step; this"
            " preview uses the built-in one."
        )
    try:
        blocks = await asyncio.to_thread(parse_blocks, data, mime_type)
        pieces = await asyncio.to_thread(
            chunk_document,
            blocks,
            strategy=strategy,
            target_tokens=target,
            overlap_pct=overlap,
            mime_type=mime_type,
        )
    except DocumentTooLargeError as error:
        raise ApiError(422, "document_too_large", str(error)) from error
    except Exception as error:  # a file the parser cannot read is the user's to fix
        raise ApiError(
            422, "unreadable", f"Couldn't read this file as {mime_type} ({type(error).__name__})."
        ) from error
    counted = [count_tokens(piece.text) for piece in pieces]
    shown = [
        SplitPieceOut(
            ord=ordinal,
            text=piece.text,
            tokens=tokens,
            headings_path=[str(h) for h in piece.metadata.get("headings_path") or []],
            page=(
                int(piece.metadata["page"]) if isinstance(piece.metadata.get("page"), int) else None
            ),
        )
        for ordinal, (piece, tokens) in enumerate(zip(pieces, counted, strict=True))
    ][:_SPLIT_PREVIEW_MAX]
    return SplitPreviewOut(
        pieces=shown,
        total_pieces=len(pieces),
        total_tokens=sum(counted),
        strategy=strategy,
        target_tokens=target,
        overlap_pct=overlap,
        warnings=warnings,
    )


@knowledge_router.post("/{kb_id}/documents/preview", dependencies=[NotAttached])
async def preview_document(
    kb_id: str, body: DocumentCreate, ctx: WorkspaceDep, deps: DepsDep
) -> DocumentPreview:
    """Describe the fields in a structured file, to drive the field picker (P4.1).

    Takes the same payload as document create so the client has nothing to
    reshape between previewing a file and indexing it — and so a URL that
    previews is a URL that will fetch, through the same egress policy.

    **Editor**, not viewer, even though it only reads: it exists to serve the
    add-document flow, which is editor-only, and it makes the server fetch a
    caller-supplied URL. Handing that to viewers would widen who can aim the
    server's outbound requests for no one's benefit.
    """
    from tamtree_nodes.chunking import record_format

    async with _tx(deps, ctx.workspace_id) as conn:
        await _kb_exists(conn, kb_id)

    if body.source_kind == "local_volume":
        # P7.1: the field picker previews *one* file, and a server folder is a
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
    from tamtree_plugin_sdk.http_client import SafeHttpClient

    from tamtree_server.settings import Settings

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
    from tamtree_nodes.chunking import decode_records
    from tamtree_nodes.declarative import DeclarativeOperationError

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
    from tamtree_nodes.chunking import render_value

    return render_value(value)[:80]


@knowledge_router.patch("/{kb_id}/documents/{document_id}", dependencies=[NotAttached])
async def update_document(
    kb_id: str, document_id: str, body: DocumentPatch, ctx: WorkspaceDep, deps: DepsDep
) -> DocumentOut:
    """Edit a document's title and tags (P3.3).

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
            assignments = ", ".join(
                "tags = CAST(:tags AS jsonb)" if key == "tags" else f"{key} = :{key}"
                for key in fields
            )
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


@knowledge_router.post("/{kb_id}/documents/{document_id}/cancel", dependencies=[NotAttached])
async def cancel_document_ingest(
    kb_id: str, document_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> DocumentOut:
    """Knowledge indexing 4.2: stop a document's queued or running ingest.

    The workflow is cancelled (1.2's one id), and the row is marked failed with
    "Cancelled" so the stranded-document sweep (1.4) leaves it alone and a
    Re-ingest can start it again. A document that is not queued or processing
    is returned unchanged: there is nothing to stop."""
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(f"{_DOC_SELECT} WHERE id = :id AND kb_id = :kb"),
                {"id": document_id, "kb": kb_id},
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"document {document_id} not found")
        if str(row.status) not in ("pending", "ingesting"):
            return _document_out(row)
    await _cancel_ingests(deps, [document_id])
    async with _tx(deps, ctx.workspace_id) as conn:
        await conn.execute(
            text(
                "UPDATE kb_documents SET status = 'error', ingest_stage = '',"
                " error = 'Cancelled. Re-ingest to start it again.', updated_at = now()"
                " WHERE id = :id AND kb_id = :kb AND status IN ('pending', 'ingesting')"
            ),
            {"id": document_id, "kb": kb_id},
        )
        updated = (
            await conn.execute(
                text(f"{_DOC_SELECT} WHERE id = :id AND kb_id = :kb"),
                {"id": document_id, "kb": kb_id},
            )
        ).first()
    return _document_out(updated if updated is not None else row)


@knowledge_router.post("/{kb_id}/documents/{document_id}/reingest", dependencies=[NotAttached])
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
        # P6.1: same reasoning as `reindex_kb` — an explicit re-ingest must do
        # the work, so it clears the D-K7 change-detection state rather than
        # being skipped by it.
        await conn.execute(
            text(
                "UPDATE kb_documents SET content_hash = '', config_fingerprint = ''"
                " WHERE id = :id AND kb_id = :kb"
            ),
            {"id": document_id, "kb": kb_id},
        )
    if not await _readable_again(deps, ctx.workspace_id, row):
        return await _mark_needs_reupload(deps, ctx.workspace_id, kb_id, [str(row.id)], row)
    await _trigger_ingest(deps, ctx.workspace_id, document_id)
    return _document_out(row)


#: A document whose re-ingest needs its file again. Since knowledge indexing
#: 1.5 an upload keeps its file, so this is left only for uploads indexed before
#: that, whose file was deleted once indexed (ADR 0032's original rule) and is
#: no longer in Assets either. Studio flags the row.
NEEDS_REUPLOAD = "needs_reupload"


async def _readable_again(deps: V1Deps, workspace_id: str, row: Any) -> bool:
    """Whether a re-ingest can get this document's content back: from its
    origin, from the original Tamtree kept (1.5), or from the Assets copy an
    older upload may still have (H4). In that order — cheapest first."""
    return (
        await _refetchable(deps, workspace_id, row)
        or await _original_kept(deps, row)
        or await _restore_from_asset(deps, workspace_id, row)
    )


async def _original_kept(deps: V1Deps, row: Any) -> bool:
    """1.5: an upload's file is kept at its `content_ref` while the document
    exists. Asked of the store by key listing, so a re-index of a hundred
    uploads does not read a hundred files to find out."""
    if str(row.source_kind) != "upload" or deps.object_store is None:
        return False
    content_ref = _as_dict(row.source_config).get("content_ref")
    if not content_ref:
        return False
    async for key, _modified in deps.object_store.iter_keys(str(content_ref)):
        if key == content_ref:
            return True
    return False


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
    """H4: put an upload's file back from the asset it came from, if that asset
    is still live in Assets. Returns whether it did.

    The bytes go back to the document's own `content_ref` — the same key, so
    the source config (and with it the change-detection fingerprint) is
    unchanged, and since 1.5 they then stay there like any upload's original.
    Reached only for an upload indexed before 1.5, whose file was deleted once
    indexed. A trashed, expired or deleted asset is not "in Assets", and the
    document falls back to needing a re-upload.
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

    from tamtree_server import assets_service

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
    "/{kb_id}/documents/{document_id}",
    status_code=204,
    response_class=Response,
    dependencies=[NotAttached],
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
        # 1.2: the whole subtree. A crawl's pages are child rows that cascade
        # away with the parent at the database, so their vectors have to be
        # deleted here or they stay searchable with nothing left to name them.
        subtree = [
            str(row.id)
            for row in (
                await conn.execute(
                    text(
                        "WITH RECURSIVE tree(id) AS ("
                        " SELECT id FROM kb_documents WHERE id = :id"
                        " UNION SELECT d.id FROM kb_documents d"
                        " JOIN tree ON d.parent_document_id = tree.id)"
                        " SELECT id FROM tree"
                    ),
                    {"id": document_id},
                )
            ).all()
        ]
        # And an ingest still running for any of them stops first, so it cannot
        # write vectors after this has deleted them. `ChunkWriter`'s re-check of
        # the row covers a pass too far along to notice the cancel.
        await _cancel_ingests(deps, subtree)
        # ADR D1: the store first, and strictly. The row is the only record of
        # where the content went; deleting it while the store kept the chunks
        # would leave them searchable and unfindable.
        try:
            await _delete_from_store(deps, conn, ctx.workspace_id, kb_id, document_ids=subtree)
        except StoreUnavailableError as error:
            raise ApiError(503, "store_unavailable", f"{error}; nothing was deleted") from error
        except KnowledgeProviderError as error:
            raise ApiError(409, "cannot_delete", str(error)) from error
        # 1.5: the files this subtree kept (an upload's original, a fetched
        # page's bytes not yet released), read before the rows go.
        refs = [
            str(row.ref)
            for row in (
                await conn.execute(
                    text(
                        "SELECT source_config->>'content_ref' AS ref FROM kb_documents"
                        " WHERE id = ANY(:ids) AND source_config->>'content_ref' IS NOT NULL"
                    ),
                    {"ids": subtree},
                )
            ).all()
        ]
        await conn.execute(
            text("DELETE FROM kb_documents WHERE id = :id AND kb_id = :kb"),
            {"id": document_id, "kb": kb_id},
        )
    await _delete_objects(deps, refs)
    return Response(status_code=204)


@knowledge_router.post("/{kb_id}/reindex", dependencies=[NotAttached])
async def reindex_kb(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> DocumentPage:
    """Re-read every document into a new index generation, then swap (2.3).

    Kept for the clients that call it; it is `POST /rebuild` with the
    documents back. The in-place purge it used to do (the 1.0 stopgap) is
    gone: search keeps answering from the current generation until the new
    one is complete."""
    await _start_rebuild(deps, ctx.workspace_id, kb_id)
    rows = await _document_rows(deps, ctx.workspace_id, kb_id)
    return DocumentPage(items=[_document_out(row) for row in rows])


@knowledge_router.get("/{kb_id}/rebuild/preflight")
async def rebuild_preflight(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> RebuildPreflightOut:
    """2.3: what a rebuild on the KB's saved settings would do — how many
    documents, how many cannot be read again, the tokens and what they cost
    to embed, and whether it moves stores — for the dialog that asks first."""
    async with _tx(deps, ctx.workspace_id) as conn:
        kb = await _rebuild_kb(conn, kb_id)
        stats = (
            await conn.execute(
                text(
                    "SELECT count(*) AS documents,"
                    " coalesce(sum(token_count), 0) AS tokens,"
                    " count(*) FILTER (WHERE parent_document_id IS NULL AND"
                    "  ((source_kind = 'upload' AND status = 'needs_reupload')"
                    "   OR source_kind = 'workflow')) AS cannot_rebuild"
                    " FROM kb_documents WHERE kb_id = :kb"
                ),
                {"kb": kb_id},
            )
        ).one()
        serving = await active_generation(conn, kb_id)
        supported, detail = True, ""
        try:
            adapter = await _rebuild_adapter(deps, conn, ctx.workspace_id, kb)
            if not isinstance(adapter, CollectionLifecycle):
                supported, detail = False, _NO_LIFECYCLE
        except ApiError as error:
            supported, detail = False, error.message
    return RebuildPreflightOut(
        documents=int(stats.documents),
        cannot_rebuild=int(stats.cannot_rebuild),
        tokens=int(stats.tokens),
        cost_usd=await _embedding_cost(
            deps, ctx.workspace_id, str(kb.embed_profile or ""), int(stats.tokens)
        ),
        moving=(
            serving is not None
            and serving.connection_id is not None
            and serving.connection_id != str(kb.vector_store_connection_id)
        ),
        supported=supported,
        detail=detail,
    )


@knowledge_router.post("/{kb_id}/rebuild", dependencies=[NotAttached])
async def rebuild_kb(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> KbOut:
    """2.3: build a new index generation on the KB's saved settings, then
    swap. Search keeps answering from the current one until every document
    is in the new one; the store holds two copies meanwhile."""
    await _start_rebuild(deps, ctx.workspace_id, kb_id)
    async with _tx(deps, ctx.workspace_id) as conn:
        return await _load(conn, kb_id)


@knowledge_router.post("/{kb_id}/rebuild/cancel", dependencies=[NotAttached])
async def cancel_kb_rebuild(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> KbOut:
    """2.3: stop a rebuild. The current generation never stopped answering;
    the one being built is dropped, and a document added during the rebuild
    (so only in it) is read again into the current one."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _kb_exists(conn, kb_id)
        try:
            building, again = await cancel_rebuild(conn, kb_id)
        except RebuildError as error:
            raise ApiError(409, error.code, error.message) from error
        vector_store = (
            await conn.execute(
                text("SELECT vector_store FROM knowledge_bases WHERE id = :kb"), {"kb": kb_id}
            )
        ).scalar()
    await RebuildCoordinator(engine=deps.db, registry=deps.registry).drop(
        ctx.workspace_id,
        connection_id=building.connection_id,
        vector_store=str(vector_store or ""),
        key=building.key,
        kb_id=kb_id,
        reason="cancelled",
    )
    for document_id in again:
        await _trigger_ingest(deps, ctx.workspace_id, document_id)
    async with _tx(deps, ctx.workspace_id) as conn:
        return await _load(conn, kb_id)


@knowledge_router.post("/{kb_id}/rebuild/swap", dependencies=[NotAttached])
async def swap_kb_rebuild(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> KbOut:
    """2.3: swap now, with documents still missing from the new generation.
    They are marked Not searchable (re-ingesting one adds it). A rebuild with
    every document in swaps by itself; this is for one that cannot finish."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _kb_exists(conn, kb_id)
        if not await swap_generation(conn, kb_id, allow_missing=True):
            raise ApiError(409, "no_rebuild", "this knowledge base is not being rebuilt")
    await RebuildCoordinator(engine=deps.db, registry=deps.registry).retire(ctx.workspace_id, kb_id)
    async with _tx(deps, ctx.workspace_id) as conn:
        return await _load(conn, kb_id)


_NO_LIFECYCLE = (
    "This vector store cannot build a second collection beside the first, so a rebuild"
    " would mean emptying this knowledge base first. Update the store's plugin to rebuild."
)


async def _rebuild_kb(conn: AsyncConnection, kb_id: str) -> Any:
    kb = (
        await conn.execute(
            text(
                "SELECT backing, vector_store, vector_store_connection_id, embed_profile"
                " FROM knowledge_bases WHERE id = :kb"
            ),
            {"kb": kb_id},
        )
    ).first()
    if kb is None:
        raise ApiError(404, "not_found", f"knowledge base {kb_id} not found")
    if kb.backing != "vector_store":
        raise ApiError(
            409,
            "rebuild_unsupported",
            "This knowledge base's index lives in its provider, which keeps it up to date.",
        )
    return kb


async def _rebuild_adapter(
    deps: V1Deps, conn: AsyncConnection, workspace_id: str, kb: Any
) -> VectorStoreAdapter:
    try:
        return await resolve_kb_adapter(
            conn,
            deps.registry,
            workspace_id=workspace_id,
            vector_store=str(kb.vector_store or ""),
            connection_id=(
                str(kb.vector_store_connection_id)
                if kb.vector_store_connection_id is not None
                else None
            ),
        )
    except EgressPolicyError as error:
        raise ApiError(422, "egress_blocked", str(error)) from error
    except (UnknownVectorStoreError, ConnectionMisconfiguredError) as error:
        raise ApiError(422, "validation_error", str(error)) from error


async def _start_rebuild(deps: V1Deps, workspace_id: str, kb_id: str) -> None:
    """Record the building generation and queue every document that can be
    read again. Refused while one runs, and for a store that cannot hold a
    second collection: never a rebuild in place."""
    async with _tx(deps, workspace_id) as conn:
        kb = await _rebuild_kb(conn, kb_id)
        if await rebuild_progress(conn, kb_id) is not None:
            raise ApiError(409, "rebuild_running", "This knowledge base is already being rebuilt.")
        adapter = await _rebuild_adapter(deps, conn, workspace_id, kb)
        if not isinstance(adapter, CollectionLifecycle):
            raise ApiError(409, "rebuild_unsupported", _NO_LIFECYCLE)
        await begin_rebuild(conn, kb_id)
        rows = (
            await conn.execute(
                text(f"{_DOC_SELECT} WHERE kb_id = :kb ORDER BY created_at"), {"kb": kb_id}
            )
        ).all()
    # ADR D1: only what can be fetched again is re-read. The rest keep
    # answering from the current generation until the swap.
    queued = [str(row.id) for row in rows if await _readable_again(deps, workspace_id, row)]
    # A document that cannot be read again is flagged, as a single re-ingest
    # flags it. Left "ready", it counted as still to come: the rebuild sat at
    # "3 of 4" for good, never swapped, and never offered the switch-over a
    # failed document gets (journey review, 2026-12-13). Workflow-written
    # documents already count as unrebuildable without a flag.
    unreadable = [
        str(row.id)
        for row in rows
        if str(row.id) not in queued and str(row.source_kind) != "workflow"
    ]
    if unreadable:
        await _mark_needs_reupload(deps, workspace_id, kb_id, unreadable)
    if queued:
        async with _tx(deps, workspace_id) as conn:
            await conn.execute(
                text(
                    "UPDATE kb_documents SET status = 'pending', updated_at = now()"
                    " WHERE kb_id = :kb AND id = ANY(:ids)"
                ),
                {"kb": kb_id, "ids": queued},
            )
    for document_id in queued:
        await _trigger_ingest(deps, workspace_id, document_id)
    if not queued:
        # Nothing to wait for: a KB with no documents swaps at once.
        await RebuildCoordinator(engine=deps.db, registry=deps.registry).advance(
            workspace_id, kb_id
        )


async def _embedding_cost(
    deps: V1Deps, workspace_id: str, embed_profile: str, tokens: int
) -> float | None:
    """What embedding `tokens` with the profile costs, from the recorded
    price; `None` when there is none to go by."""
    from tamtree_server.modelresolver import PostgresModelResolver

    if deps.crypto is None:
        return None
    try:
        models = PostgresModelResolver(deps.db, deps.crypto)
        profile = (
            await models.resolve_profile(workspace_id, embed_profile)
            if embed_profile
            else await models.resolve_builtin(workspace_id, "embedding")
        )
        if profile is None:
            return None
        pricing = await models.resolve_pricing(
            str(profile.get("provider") or ""), str(profile.get("model") or "")
        )
    except Exception:  # an estimate is never worth failing the dialog over
        _log.debug("no embedding price for %s", embed_profile, exc_info=True)
        return None
    if not pricing or pricing.get("input_per_1k") is None:
        return None
    return round(float(pricing["input_per_1k"]) * tokens / 1000, 4)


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


@knowledge_router.post("/{kb_id}/sync", dependencies=[NotAttached])
async def sync_kb(kb_id: str, ctx: WorkspaceDep, deps: DepsDep) -> DocumentPage:
    """P6.4: re-fetch this KB's documents now, without waiting for the sweep.

    Two things make this cheap rather than a re-index in disguise, and both are
    deliberate.

    It **honours the D-K7 hash skip** — unlike `reindex`, it does not clear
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
    """ADR D1: a document needs somewhere to go before anything is stored.

    An unbound KB answers `409 needs_storage` — checked before an upload's
    bytes are written, so a refused document leaves nothing behind. A provider
    KB takes documents only when its provider ingests (`Ingestable`, O5); one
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
    # H2: a draft's documents are queued when its wizard finishes, not before —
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
    """H1: an upload document's bytes, name and type, read from an asset. A
    file that has expired or been deleted is a `409 asset_expired` the wizard
    turns into "upload it again"."""
    from tamtree_engine import WorkspaceObjectStore

    from tamtree_server import assets_service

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


def _validated_upload(data: bytes, filename: str, mime: str) -> str:
    """Refuse an upload the pipeline cannot take, and return the mime type to
    store: the caller's own when it names one, the sniffed type's when it was
    generic (empty, octet-stream). Knowledge indexing 1.6."""
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ApiError(
            413,
            "document_too_large",
            f"This file is {len(data) / 1_048_576:.1f} MB; the limit for one document is"
            f" {MAX_DOCUMENT_BYTES // 1_048_576} MB. Split it into smaller files.",
        )
    kind = sniff_document_type(data, filename, mime)
    if kind is None:
        supported = ", ".join(t.label for t in SUPPORTED_DOCUMENT_TYPES)
        raise ApiError(
            422,
            "unsupported_type",
            f"{filename or 'This file'} isn't a type Tamtree can read. Supported: {supported}.",
            detail={"supported": [ext for t in SUPPORTED_DOCUMENT_TYPES for ext in t.extensions]},
        )
    generic = mime.split(";", 1)[0].strip().lower() in ("", "application/octet-stream")
    return kind.mime if generic or kind.binary else mime


async def _duplicate_of(
    deps: V1Deps, workspace_id: str, kb_id: str, sha256: str
) -> dict[str, str] | None:
    """An upload in this knowledge base with exactly these bytes, if any."""
    async with _tx(deps, workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT id, title, uri FROM kb_documents WHERE kb_id = :kb"
                    " AND source_kind = 'upload' AND source_config->>'sha256' = :hash"
                    " ORDER BY created_at LIMIT 1"
                ),
                {"kb": kb_id, "hash": sha256},
            )
        ).first()
    if row is None:
        return None
    return {"id": str(row.id), "label": str(row.title or row.uri or row.id)}


async def _replace_duplicate(
    deps: V1Deps, workspace_id: str, kb_id: str, document_id: str, body: DocumentCreate
) -> DocumentOut:
    """`on_duplicate: replace`: the same bytes are already there, so keep that
    document — its id, its file — take this upload's name and tags, and
    index it again."""
    async with _tx(deps, workspace_id) as conn:
        await conn.execute(
            text(
                "UPDATE kb_documents SET title = COALESCE(NULLIF(:title, ''), title),"
                " tags = CAST(:tags AS jsonb), content_hash = '', config_fingerprint = '',"
                " status = 'pending', updated_at = now()"
                " WHERE id = :id AND kb_id = :kb"
            ),
            {
                "title": body.title or "",
                "tags": _json(_clean_tags(body.tags)),
                "id": document_id,
                "kb": kb_id,
            },
        )
        row = (
            await conn.execute(text(f"{_DOC_SELECT} WHERE id = :id"), {"id": document_id})
        ).first()
    await _trigger_ingest(deps, workspace_id, document_id)
    return _document_out(row)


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
    mapping since P3.3 — `tags` is a jsonb array, and a second helper that
    called `json.dumps` differently would be one too many."""
    import json

    return json.dumps(value)
