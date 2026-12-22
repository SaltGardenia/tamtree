"""Server-side KB ingest seams: `PostgresKbStore` (document lifecycle) and
`ServerIngestor` (the heavy pipeline). Injected onto `RuntimeContext` at worker
boot so `KbIngestWorkflow` can run them as activities — the engine stays free of
the nodes/AI stacks; this module composes them here in the server.
"""

import asyncio
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.models import IngestPlan, IngestResult
from tamtree_engine.stores import ModelResolver, ObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_nodes.knowledge.sources import normalize_exclude_selectors
from tamtree_plugin_sdk.extensions import SourceDocument
from tamtree_plugin_sdk.host import HostServices
from tamtree_plugin_sdk.http_client import SafeHttpClient
from tamtree_plugin_sdk.knowledge_provider import Ingestable, IngestDocument
from tamtree_plugin_sdk.vectorstore import VectorStoreAdapter

from tamtree_server.db.tenant import set_tenant
from tamtree_server.knowledge.indexing import (
    STAGE_INDEXING,
    ChunkWriter,
    EmbeddingDriftError,
    resolve_redactor,
)

# The embed→store tail is shared with the workflow write path rather than
# written twice. `EmbeddingDriftError` is re-exported here because this is where
# it has always been imported from — moving the definition without the name
# would have been a rename dressed up as a refactor.
from tamtree_server.knowledge.pipeline import (
    KbPipeline,
    ServerPipelineContext,
    parse_pipeline,
    run_stage,
)
from tamtree_server.knowledge.providers import resolve_provider
from tamtree_server.knowledge.retrieval import KnowledgeBaseUnboundError
from tamtree_server.knowledge.vector_store_resolution import resolve_kb_adapter
from tamtree_server.plugins.declarative import (
    declarative_source_specs,
    resolve_knowledge_source,
)

if TYPE_CHECKING:
    from tamtree_nodes.knowledge.chunking import Block, FieldMap
    from tamtree_nodes.prep import PrepConfig, Redactor

logger = logging.getLogger(__name__)

__all__ = ["EmbeddingDriftError", "PostgresKbStore", "ServerIngestor"]

_MAX_ERROR_LEN = 500
_MAX_STAGE_LEN = 200
_MAX_TITLE_LEN = 300
# Advisory notes render on a table row, so they are one sentence long by
# design. The cap is a backstop against a selector string pasted in wholesale.
_MAX_WARNING_LEN = 500

#: Ingest stages, in the order a document passes through them.
#: The vocabulary is the platform's, not each source's: `report_stage` accepts
#: any string (a source may say something more specific — the crawl says
#: "discovering"), but these are the ones the built-in pipeline writes and the
#: ones the UI has plain-language copy for. `preparing` joins between PARSING
#: and EMBEDDING.
STAGE_FETCHING = "fetching"
STAGE_PARSING = "parsing"
#: Redaction and prep, between parsing and embedding. The
#: frontend's label for it (`INGEST_STAGE_LABEL`) was written when the stage
#: was planned, so only this constant and its `report_stage` call were missing.
STAGE_PREPARING = "preparing"
#: The last two — `embedding` and `indexing` — are `knowledge_indexing`'s:
#: the shared tail is what reaches them, so it is what reports them, and
#: two definitions of one stage name is how the UI's copy stops matching.
# The fallback kind for a child whose emitter named none — which now means
# a *fetched* child: its bytes are already stored, so nothing needs to route it.
# Deliberately served by no registered source, so it cannot be re-ingested; a
# child that must be is the case `SourceDocument.source_kind` exists for.
_CHILD_SOURCE_KIND = "child"


def _content_hash(
    fetched: "list[tuple[SourceDocument, bytes]]", discovered: "Sequence[str]" = ()
) -> str:
    """sha256 over everything this fetch produced (change detection).

    The uri, the mime type and the length are folded in ahead of each body, not
    just the bytes: a source that renames a document, or starts serving the
    same bytes as `text/html` instead of `text/plain`, has changed what the
    ingest will produce even though the payload is identical. The length
    delimiter is what stops two different splits of the same concatenated bytes
    hashing alike.

    **`discovered` is what makes the hash meaningful for a discovery source,
    and leaving it out was a real trap.** A crawl fetches nothing and
    emits children, so its `fetched` list is empty — and the hash of an empty
    list is a constant. Every crawl after the first would have matched it and
    skipped, so a site would have been enumerated exactly once and never again.
    Folding in the discovered URIs makes the crawl's "content" what it actually
    is: the set of pages the site currently has.

    Only folded in when there are any, so a single-document source hashes
    exactly as it did before this argument existed.
    """
    digest = hashlib.sha256()
    for doc, data in fetched:
        digest.update(f"{doc.uri}\0{doc.mime_type}\0{len(data)}\0".encode())
        digest.update(data)
    if discovered:
        # Sorted: discovery order is a property of the sitemap or the link
        # graph, not of the site's content, and a reordering is not a change.
        digest.update(b"\0discovered\0")
        for uri in sorted(discovered):
            digest.update(f"{uri}\0".encode())
    return digest.hexdigest()


def _config_fingerprint(
    plan: IngestPlan,
    *,
    source_version: int = 1,
    prep: "PrepConfig | None" = None,
    pipeline: "KbPipeline | None" = None,
) -> str:
    """sha256 over the settings that decide what the fetched bytes become.

    Equal bytes plus an equal fingerprint is what licenses the skip, so
    everything that would change a chunk — its text *or* the metadata copied
    onto it — has to be in here. Hence `title` and `tags` alongside the
    chunking knobs: ingest copies both onto every chunk, so a tag edit that did
    not move this hash would be silently discarded by the very re-ingest the
    user triggered to apply it.

    `title` has one wrinkle worth stating, because it looks like a bug on the
    second sync and is not. A document whose title was *extracted* rather than
    author-set has `title=""` on its first ingest and the extracted value from
    then on, so the fingerprint moves once and one extra full ingest follows.
    It converges immediately after: every later plan reads the same stored
    title. Prep config and DOM selectors join this dict.

    **`source_version` joins it too, but only above 1.** A declarative
    source declares its record mapping in its spec, so an author who rewrites
    `embed_keys` and bumps the version would otherwise fetch byte-identical
    records, match the stored hash and skip — leaving the new mapping unapplied
    and looking like the edit did nothing. Omitted at version 1 deliberately:
    "first version" and "unversioned" are the same claim, and that is exactly
    what every fingerprint written before this meant, so no existing document
    is re-embedded for having gained the key.
    """
    payload = json.dumps(
        {
            **({"source_version": source_version} if source_version > 1 else {}),
            # Only when something is actually configured, for the reason
            # `source_version` is only included above 1 — a document that
            # prepares nothing must hash exactly as it did before, or every
            # existing document re-embeds on its next sync for no gain.
            **(
                {"prep": prep.fingerprint_payload()}
                if prep is not None and not prep.is_noop
                else {}
            ),
            # A pipeline changes what a document becomes, so it
            # re-ingests; only when one is set, for the reason `prep` is — the
            # default pipeline must hash exactly as every document did before.
            **({"pipeline": pipeline.fingerprint_payload()} if pipeline is not None else {}),
            "embed_profile": plan.embed_profile,
            "chunk_strategy": plan.chunk_strategy,
            "chunk_target_tokens": plan.chunk_target_tokens,
            "chunk_overlap_pct": plan.chunk_overlap_pct,
            "field_map": plan.source_config.get("field_map"),
            "title": plan.title,
            "tags": sorted(plan.tags),
            # Narrowing the page changes the text that gets embedded, so a
            # selector edit has to force a re-ingest exactly as a chunking change
            # does. Normalized through the same helper the source uses, or
            # `"nav, footer"` and `["nav", "footer"]` would hash differently
            # while meaning the same thing.
            "content_selector": str(plan.source_config.get("content_selector") or ""),
            "exclude_selectors": sorted(
                normalize_exclude_selectors(plan.source_config.get("exclude_selectors"))
            ),
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _child_source_config(doc: SourceDocument) -> dict[str, Any]:
    """The child row's `source_config`: the source's own keys, then ours.

    `content_ref` is **omitted entirely** when the child was discovered rather
    than fetched, rather than written as `null`. That is the whole distinction
    between "not yet fetched" and "fetched and the bytes went missing": a reader
    tests for the key, and a null would collapse the two into one ambiguous state
    that the progress UI and retry logic would both have to guess about.

    The source's `source_config` goes in first so the platform's keys win a clash
    — a source cannot forge the content pointer its later ingest reads.
    """
    config: dict[str, Any] = dict(doc.source_config)
    config["metadata"] = doc.metadata
    if doc.content_ref is not None:
        config["content_ref"] = doc.content_ref
    return config


def _as_tags(value: Any) -> list[str]:
    """A `tags` jsonb column as a list of strings.

    Defensive in the same way `_as_dict` is: asyncpg may hand back a str, and
    a malformed value must produce an untagged document rather than fail the
    ingest — tags are for filtering, not for correctness."""
    if isinstance(value, str) and value:
        try:
            value = json.loads(value)
        except ValueError:
            return []
    if isinstance(value, list):
        return [str(tag) for tag in value if str(tag).strip()]
    return []


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    return {}


#: How long a prep script may run. The Code node's own default; a prep step is
#: a text transform, not a job, and a script that needs longer is a pipeline
#: rather than an ingest setting.
_PREP_CODE_TIMEOUT_S = 30


def _ingest_stage_reporter(ctx: "_IngestContext") -> Any:
    """The shared tail's progress channel, wired to this document's row.

    The writer knows only that it moved from embedding to indexing; *where* that
    gets recorded is the ingest pipeline's business, because a workflow write has
    no document row being watched by a polling UI. Best-effort all the way down —
    `report_stage` never raises.
    """

    async def report(stage: str) -> None:
        await ctx.report_stage(stage)

    return report


def _declared_field_map(source: object) -> "FieldMap | None":
    """The record mapping a source declares for itself, if it declares one.

    Reflective by design — see the call site. Type-checked rather than trusted:
    a source that names the attribute something else entirely must be ignored,
    not crash an ingest, because the whole point of asking reflectively is that
    a source need not know the question was going to be asked.
    """
    from tamtree_nodes.knowledge.chunking import FieldMap

    declared = getattr(source, "field_map", None)
    return declared if isinstance(declared, FieldMap) else None


def _nameable_uri(plan: IngestPlan) -> str:
    """The document's uri, unless that uri *is* its object-store key.

    An upload with no filename gets `uri = content_ref` at create time, and a
    content ref ends in a uuid — so left alone, title extraction would name a
    document after a random identifier and then persist it, which is worse than
    leaving it unnamed. The ingest knows exactly which string that is, so this
    checks rather than guessing at uuid-shaped segments.
    """
    if plan.uri and plan.uri == str(plan.source_config.get("content_ref") or ""):
        return ""
    return plan.uri


def _document_metadata(plan: IngestPlan, doc: SourceDocument, title: str) -> dict[str, Any]:
    """The document-level facts copied onto every one of its chunks.

    Copied rather than joined: retrieval filters run inside the vector store,
    which has no `kb_documents` to join against — an external adapter has no SQL
    at all. Denormalising here is what makes `{"tags": ["billing"]}` a filter
    every store can answer, and the cost is bounded because a reingest rewrites
    every chunk of the document anyway.

    Empty values are omitted rather than written as `""`/`[]`, for the same
    reason the per-piece keys are: chunk metadata is queried with jsonb `@>`, and
    a key that is present-but-empty on every chunk is weight in the index for a
    filter that can never match it.
    """
    metadata: dict[str, Any] = {"source_kind": plan.source_kind}
    if doc.mime_type:
        metadata["mime"] = doc.mime_type
    if title:
        metadata["title"] = title
    if plan.tags:
        metadata["tags"] = list(plan.tags)
    # Whatever the source knew about where this came from — `filename` for an
    # upload, `url` for a fetch. Taken from the source's own metadata rather
    # than guessed from `source_kind`, so a new source kind needs no edit here.
    for key in ("filename", "url"):
        value = str(doc.metadata.get(key) or "")
        if value:
            metadata[key] = value
    # Who may see this document, as its source reported it (a connector
    # reads it from the source system's permissions). A restricted knowledge
    # base shows a chunk only to a principal listed here.
    principals = doc.metadata.get("allowed_principals")
    if isinstance(principals, list) and principals:
        metadata["allowed_principals"] = [str(p) for p in principals if p]
    return metadata


class PostgresKbStore:
    """`KbStore` seam: owns the kb_documents status machine and reads the KB +
    document config the ingest needs. RLS-scoped per call.

    It also deletes the document's original from
    the object store once the document reaches a terminal state — `ready`, or
    `error` after the workflow's last retry, which is the only time
    `fail_ingest` is called. The original is held only while an ingest might
    still need it. `object_store` is optional so a store built without one (a
    test, a pipeline-only worker) still runs the status machine.
    """

    def __init__(self, engine: AsyncEngine, object_store: ObjectStore | None = None) -> None:
        self._engine = engine
        self._object_store = object_store

    async def prepare_ingest(self, workspace_id: str, document_id: str) -> IngestPlan:
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT d.kb_id, d.source_kind, d.source_config,"
                        " d.title, d.tags, d.uri,"
                        " d.content_hash, d.config_fingerprint, d.chunk_count,"
                        " k.embed_profile, k.chunk_target_tokens, k.chunk_overlap_pct,"
                        " k.chunk_strategy, k.embed_model, k.embed_dim, k.prep, k.pipeline"
                        " FROM kb_documents d JOIN knowledge_bases k ON k.id = d.kb_id"
                        " WHERE d.id = :doc AND d.workspace_id = :ws"
                    ),
                    {"doc": document_id, "ws": workspace_id},
                )
            ).first()
            if row is None:
                raise KeyError(f"kb document {document_id!r} not found")
            await conn.execute(
                text(
                    "UPDATE kb_documents SET status = 'ingesting', error = '', updated_at = now()"
                    " WHERE id = :doc"
                ),
                {"doc": document_id},
            )
        return IngestPlan(
            workspace_id=workspace_id,
            kb_id=str(row.kb_id),
            document_id=document_id,
            embed_profile=str(row.embed_profile or ""),
            chunk_target_tokens=int(row.chunk_target_tokens),
            chunk_overlap_pct=int(row.chunk_overlap_pct),
            chunk_strategy=str(row.chunk_strategy or "auto"),
            title=str(row.title or ""),
            tags=_as_tags(row.tags),
            uri=str(row.uri or ""),
            embed_model=str(row.embed_model or ""),
            embed_dim=int(row.embed_dim or 0),
            content_hash=str(row.content_hash or ""),
            config_fingerprint=str(row.config_fingerprint or ""),
            chunk_count=int(row.chunk_count or 0),
            source_kind=str(row.source_kind),
            source_config=_as_dict(row.source_config),
            prep=_as_dict(row.prep),
            pipeline=_as_dict(row.pipeline) or None,
        )

    async def complete_ingest(
        self, workspace_id: str, document_id: str, *, chunk_count: int
    ) -> None:
        await self._set_status(
            workspace_id, document_id, status="ready", chunk_count=chunk_count, error=""
        )
        await self._delete_original(workspace_id, document_id)

    async def fail_ingest(self, workspace_id: str, document_id: str, *, error: str) -> None:
        await self._set_status(
            workspace_id, document_id, status="error", error=error[:_MAX_ERROR_LEN]
        )
        await self._delete_original(workspace_id, document_id)

    async def _delete_original(self, workspace_id: str, document_id: str) -> None:
        """Drop the bytes `source_config.content_ref` points at, if any.

        An upload's file, or a fetched child's bytes. `content_ref` stays in the
        config, so the row still says "this was fetched" rather than looking
        like a child that was only discovered; re-ingesting it then needs the
        file again, which the API reports as `needs_reupload`.

        Best-effort: the document's status is already terminal, and a blob that
        outlived it is swept by the object-store GC. Raising here would retry an
        activity whose real work is done.
        """
        if self._object_store is None:
            return
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            config = (
                await conn.execute(
                    text("SELECT source_config FROM kb_documents WHERE id = :doc"),
                    {"doc": document_id},
                )
            ).scalar()
        content_ref = _as_dict(config).get("content_ref")
        if not content_ref:
            return
        try:
            await self._object_store.delete(str(content_ref))
        except Exception:
            logger.warning("could not delete the original of %s", document_id, exc_info=True)

    async def _set_status(
        self,
        workspace_id: str,
        document_id: str,
        *,
        status: str,
        error: str,
        chunk_count: int | None = None,
    ) -> None:
        # A terminal status clears the stage in the same statement that
        # sets it. Two statements would leave a window where the row says both
        # "ready" and "embedding", and the polling UI reads them together.
        assignments = "status = :status, error = :error, ingest_stage = '', updated_at = now()"
        params: dict[str, Any] = {
            "status": status,
            "error": error,
            "doc": document_id,
            "ws": workspace_id,
        }
        if chunk_count is not None:
            assignments += ", chunk_count = :chunk_count"
            params["chunk_count"] = chunk_count
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            await conn.execute(
                text(
                    f"UPDATE kb_documents SET {assignments} WHERE id = :doc AND workspace_id = :ws"
                ),
                params,
            )


class _IngestContext:
    """`IngestContext` v2 — everything a knowledge source may reach.

    v1 handed a source the object store and nothing else, which is why every
    credential-bearing or discovery-shaped source had to be written inside this
    package, reaching past the contract to the server's own tables. The four
    additions below are that contract instead: credentials through the host
    (BC-D), egress-policed HTTP, stage reporting, and child emission with the
    keying and dedupe owned here rather than by each source.

    `document_id` is the parent being ingested. It is **not** on the Protocol: a
    source has no business knowing its own document id, and `emit_child` /
    `report_stage` are the two things that would have needed it.
    """

    def __init__(
        self,
        object_store: ObjectStore,
        workspace_id: str,
        kb_id: str,
        *,
        document_id: str = "",
        engine: AsyncEngine | None = None,
        host: HostServices | None = None,
        registry: PluginRegistry | None = None,
        block_private: bool = True,
        heartbeat: Callable[[], None] | None = None,
    ) -> None:
        self.workspace_id = workspace_id
        self.kb_id = kb_id
        self._store = object_store
        self._document_id = document_id
        self._engine = engine
        self._host = host
        # The activity's heartbeat, handed down the `Ingestor` seam. It
        # rides on the context because `report_stage` is the one call every
        # phase of the pipeline — and every source — already makes at its own
        # boundaries, so the beat needs no second channel to reach them.
        self._heartbeat = heartbeat
        # Only `emit_child` needs it, to check a caller-declared `source_kind`
        # against what this instance actually serves (never a hardcoded
        # vendor list). Optional so every existing construction still works;
        # absent, the check is skipped rather than failing closed, because a
        # context with no registry cannot distinguish "unknown kind" from
        # "nothing registered yet" and refusing both would break ephemeral use.
        self._registry = registry
        self._known_kinds: frozenset[str] | None = None
        self._block_private = block_private
        # Every child URI this run emitted, in emit order. The ingestor
        # reconciles the parent's children against it — a page that vanished
        # from the sitemap must not stay in the KB answering questions — so this
        # is the record of "what the source says exists *now*".
        self.emitted_uris: list[str] = []
        # Advisory notes the source raised about its own run. Collected
        # rather than written here, so they land in the same `_record_warning`
        # call as the ingestor's own (a DOM selector that matched nothing) and
        # are cleared by the same rule — one field, one writer, rewritten every
        # ingest.
        self.warnings: list[str] = []

    async def put_object(self, data: bytes, mime_type: str) -> str:
        key = f"kb/{self.workspace_id}/{self.kb_id}/{uuid7()}"
        await self._store.put_bytes(key, data)
        return key

    async def credential(self, credential_id: str) -> dict[str, str]:
        """Decrypt one of *this workspace's* credentials.

        The workspace comes from the context, never from the caller — a source
        cannot ask for someone else's, and `HostServices.credential` enforces the
        scope regardless (BC-D). `KeyError` when the host is absent too: an
        ephemeral registry that cannot decrypt anything must look the same to a
        source as a credential that does not exist, not silently succeed with {}.
        """
        if self._host is None:
            raise KeyError(f"credential {credential_id!r} is not resolvable without a host")
        return await self._host.credential(self.workspace_id, credential_id)

    def http(self) -> SafeHttpClient:
        """The egress-policed client. The workspace's private-range posture
        travels here, so a source gets no exception the declarative tier lacks."""
        return SafeHttpClient(block_private=self._block_private)

    def beat(self) -> None:
        """Tell Temporal this activity is still alive.

        Never raises, for the same reason `report_stage` does not: a heartbeat
        is a liveness signal, and losing one must not lose an ingest that has
        already pulled gigabytes. A no-op outside Temporal — the CLI local
        runner and the tests pass no callable.
        """
        if self._heartbeat is None:
            return
        try:
            self._heartbeat()
        except Exception:
            logger.warning(
                "heartbeat failed during ingest of document %s; the ingest continues",
                self._document_id,
                exc_info=True,
            )

    async def report_stage(self, stage: str) -> None:
        """Best-effort progress. Never raises: a source that has already pulled
        gigabytes must not lose them because a progress write lost a race.

        Beats before writing. Every phase of the pipeline already reports its
        own boundary, so this is the one call that reaches all of them — and a
        source that narrates its own progress (the crawl says "discovering")
        gets the beat for free, which is the point of putting it here rather
        than at the ingestor's call sites.
        """
        self.beat()
        if self._engine is None or not self._document_id:
            return
        try:
            async with self._engine.begin() as conn:
                await set_tenant(conn, self.workspace_id)
                await conn.execute(
                    text(
                        "UPDATE kb_documents SET ingest_stage = :stage, updated_at = now()"
                        " WHERE id = :doc AND workspace_id = :ws"
                    ),
                    {
                        "stage": stage[:_MAX_STAGE_LEN],
                        "doc": self._document_id,
                        "ws": self.workspace_id,
                    },
                )
        except Exception:
            logger.warning(
                "ingest stage %r for document %s could not be recorded; the ingest continues",
                stage,
                self._document_id,
                exc_info=True,
            )

    def warn(self, message: str) -> None:
        """Collect an advisory note from the source.

        Synchronous and non-raising by contract — a source calls this from the
        middle of a walk, where an await point or a failure would be a
        surprising cost for a note about a file it skipped.
        """
        text_ = message.strip()
        if text_:
            self.warnings.append(text_)

    async def _kinds_served_here(self) -> frozenset[str]:
        """Every `source_kind` this workspace can actually ingest — both tiers.

        Cached per context: a crawl emits up to a hundred children in one pass and
        a database round-trip each to re-read the same declarative inventory would
        be paid for nothing. One read per ingest run is the right granularity —
        a source installed mid-crawl is not a case worth serving.
        """
        if self._known_kinds is not None:
            return self._known_kinds
        kinds = set(self._registry.knowledge_sources()) if self._registry is not None else set()
        if self._engine is not None:
            # Declarative sources are workspace-scoped rows, so a kind can be
            # valid here and unknown on the next instance. That asymmetry is the
            # reason this is not a module-level constant.
            kinds |= set(await declarative_source_specs(self._engine, self.workspace_id))
        self._known_kinds = frozenset(kinds)
        return self._known_kinds

    async def emit_child(self, doc: SourceDocument) -> str:
        """Create or update one child document under the parent; returns its id.

        Idempotent on `(parent, uri)` via 0052's partial unique index, so
        re-discovery of the same remote object updates its row instead of adding a
        second one. Children land `status='pending'`: they are discovered here, not
        yet parsed or embedded.

        A child may be **fetched** (`content_ref` set — its bytes are already in
        the object store) or **discovered** (`content_ref` `None` — enumeration
        found it and a later per-child ingest will read it). A second
        shape was added later; before it, a bucket listing or a sitemap crawl had to download
        everything just to enumerate it.

        Two refusals, both at emit time rather than at dispatch, so a caller bug
        surfaces where it was made instead of as a document stuck at `pending`:
        a discovered child with no `source_kind` (nothing would ingest it), and a
        `source_kind` this instance does not serve.
        """
        if self._engine is None or not self._document_id:
            raise RuntimeError("emit_child needs a database and a parent document")
        if doc.content_ref is None and not doc.source_kind:
            raise ValueError(
                f"discovered child {doc.uri!r} has no content_ref and no source_kind — "
                "nothing would ingest it later; name the source that should"
            )
        if doc.source_kind:
            served = await self._kinds_served_here()
            if served and doc.source_kind not in served:
                raise ValueError(
                    f"source_kind {doc.source_kind!r} is not registered in this workspace "
                    f"(serves: {', '.join(sorted(served))}) — the child would be unroutable"
                )
        async with self._engine.begin() as conn:
            await set_tenant(conn, self.workspace_id)
            child_id = (
                await conn.execute(
                    text(
                        "INSERT INTO kb_documents"
                        " (id, workspace_id, kb_id, parent_document_id, source_kind,"
                        "  source_config, uri, mime_type, status)"
                        " VALUES (:id, :ws, :kb, :parent, :kind,"
                        "  CAST(:config AS jsonb), :uri, :mime, 'pending')"
                        " ON CONFLICT (workspace_id, kb_id, parent_document_id, uri)"
                        " WHERE parent_document_id IS NOT NULL DO UPDATE"
                        " SET mime_type = EXCLUDED.mime_type,"
                        "     source_kind = EXCLUDED.source_kind,"
                        "     source_config = EXCLUDED.source_config,"
                        "     updated_at = now()"
                        " RETURNING id"
                    ),
                    {
                        "id": str(uuid7()),
                        "ws": self.workspace_id,
                        "kb": self.kb_id,
                        "parent": self._document_id,
                        # No kind declared keeps the platform's marker, which is
                        # what every earlier caller gets — byte-identical.
                        "kind": doc.source_kind or _CHILD_SOURCE_KIND,
                        "config": json.dumps(_child_source_config(doc)),
                        "uri": doc.uri,
                        "mime": doc.mime_type,
                    },
                )
            ).scalar_one()
        self.emitted_uris.append(doc.uri)
        return str(child_id)


class ServerIngestor:
    """`Ingestor` seam: fetch (registry KnowledgeSource) → parse/chunk (nodes) →
    embed (AI) → ensure_collection + upsert (registry VectorStoreAdapter). Heavy
    imports (nodes parse/chunk, AI embeddings) are lazy so pipeline-only workers
    never load them."""

    def __init__(
        self,
        *,
        engine: AsyncEngine,
        registry: PluginRegistry,
        object_store: ObjectStore,
        models: ModelResolver,
        block_private: bool = True,
    ) -> None:
        # `engine` is needed only to read the KB's `vector_store`: the
        # heavy `IngestPlan` is an engine-package model this batch cannot extend,
        # so the store name is looked up here rather than carried on it.
        self._engine = engine
        self._registry = registry
        self._object_store = object_store
        self._models = models
        # Declarative sources fetch through `SafeHttpClient`; the workspace egress
        # posture travels here so the declarative tier gets no private-range
        # exception the code tier would have to be granted explicitly.
        self._block_private = block_private
        # The embed→store tail, shared with the workflow write path. What
        # a pipeline indexes and what an upload indexes go through the same
        # code, which is why a KB cannot end up holding two kinds of chunk.
        self._writer = ChunkWriter(engine=engine, registry=registry, models=models)

    async def _ingesting_provider(self, workspace_id: str, kb_id: str) -> Ingestable | None:
        """The KB's provider when it is provider-backed, or `None` for a
        vector-store (or unbound) KB, which `_adapter` then handles."""
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT backing, provider, provider_config FROM knowledge_bases"
                        " WHERE id = :kb AND workspace_id = :ws"
                    ),
                    {"kb": kb_id, "ws": workspace_id},
                )
            ).one()
        if row.backing != "provider":
            return None
        provider = await resolve_provider(
            self._registry, workspace_id, str(row.provider or ""), _as_dict(row.provider_config)
        )
        if not isinstance(provider, Ingestable):
            raise RuntimeError(
                f"knowledge provider {row.provider!r} fills itself from its own sources and"
                " takes no documents"
            )
        return provider

    async def _ingest_into_provider(
        self, plan: IngestPlan, provider: Ingestable, source: Any, ctx: "_IngestContext"
    ) -> IngestResult:
        """Fetch the document and hand its bytes to the provider.

        One file per document: a provider is asked to index *this* document,
        and the ids it is later asked to delete are Tamtree's document ids. A
        source that yields several files for one document (a folder) is refused
        with a message rather than silently split into ids nothing could delete.
        """
        fetched: list[tuple[SourceDocument, bytes]] = []
        try:
            await ctx.report_stage(STAGE_FETCHING)
            iterator = await source.fetch(plan.source_config, ctx)
            async for doc in iterator:
                if doc.content_ref is None:
                    raise RuntimeError(f"source yielded {doc.uri!r} with no content_ref")
                ctx.beat()
                data = await self._object_store.get_bytes(doc.content_ref)
                if data is None:
                    raise RuntimeError(f"content {doc.content_ref!r} missing from the object store")
                fetched.append((doc, data))
            if len(fetched) != 1:
                raise RuntimeError(
                    f"a provider knowledge base takes one file per document; this source"
                    f" yielded {len(fetched)}"
                )
            doc, data = fetched[0]
            await ctx.report_stage(STAGE_INDEXING)
            outcomes = await provider.ingest(
                plan.workspace_id,
                plan.kb_id,
                [
                    IngestDocument(
                        document_id=plan.document_id,
                        title=plan.title or str(doc.metadata.get("filename") or ""),
                        uri=plan.uri or doc.uri,
                        mime_type=doc.mime_type,
                        content=data,
                        metadata={"tags": list(plan.tags)} if plan.tags else {},
                    )
                ],
            )
        finally:
            own = plan.source_config.get("content_ref")
            await self._delete_objects(
                [doc.content_ref for doc, _ in fetched if doc.content_ref != own]
            )
        errors = [outcome.error for outcome in outcomes if outcome.error]
        if errors:
            raise RuntimeError("; ".join(errors))
        return IngestResult(
            chunk_count=sum(outcome.chunk_count or 0 for outcome in outcomes), embed_dim=0
        )

    async def _adapter(self, workspace_id: str, kb_id: str) -> VectorStoreAdapter:
        """Resolve the KB's configured vector store. Raises
        `UnknownVectorStoreError` when the store is unregistered, which fails
        the ingest activity (surfaced to the KB as an ingest error).

        A KB may point at a per-workspace connection instead, which is
        read and bound here rather than at boot — one worker process serves every
        workspace, so the endpoint is a property of the KB, not of the process.
        """
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT backing, vector_store, vector_store_connection_id"
                        " FROM knowledge_bases WHERE id = :kb AND workspace_id = :ws"
                    ),
                    {"kb": kb_id, "ws": workspace_id},
                )
            ).one()
            # An unbound KB has nowhere to write; a provider KB is
            # written by its provider, not chunked and embedded here.
            if row.backing is None:
                raise KnowledgeBaseUnboundError(
                    "choose where this knowledge lives before adding documents"
                )
            return await resolve_kb_adapter(
                conn,
                self._registry,
                workspace_id=workspace_id,
                vector_store=str(row.vector_store or ""),
                connection_id=(
                    str(row.vector_store_connection_id)
                    if row.vector_store_connection_id is not None
                    else None
                ),
            )

    async def _record_source_version(self, plan: IngestPlan, version: int) -> None:
        """Stamp the resolved extension version onto the document.

        Best-effort, like `report_stage`: provenance is worth having and never
        worth losing an ingest over.
        """
        try:
            async with self._engine.begin() as conn:
                await set_tenant(conn, plan.workspace_id)
                await conn.execute(
                    text(
                        "UPDATE kb_documents SET source_version = :version, updated_at = now()"
                        " WHERE id = :doc AND workspace_id = :ws"
                    ),
                    {"version": version, "doc": plan.document_id, "ws": plan.workspace_id},
                )
        except Exception:
            logger.warning(
                "could not record source version for document %s", plan.document_id, exc_info=True
            )

    async def ingest(
        self, plan: IngestPlan, *, heartbeat: Callable[[], None] | None = None
    ) -> IngestResult:
        from tamtree_nodes.knowledge.chunking import field_map_from_config
        from tamtree_nodes.prep import prep_config_from

        # One resolution point, two tiers behind it: registry first, then
        # this workspace's declarative rows, returning the same Protocol either
        # way — nothing below here knows which tier it got.
        try:
            resolved = await resolve_knowledge_source(
                self._registry,
                workspace_id=plan.workspace_id,
                kind=plan.source_kind,
                engine=self._engine,
                block_private=self._block_private,
            )
        except KeyError as exc:
            raise RuntimeError(f"no knowledge source for kind {plan.source_kind!r}") from exc
        source = resolved.source
        # Record the version this run actually resolved, before fetching
        # rather than after, so a *failed* ingest is still attributable to the
        # spec revision that failed it. Recording, not pinning — the next run
        # resolves afresh and may legitimately get a newer version.
        await self._record_source_version(plan, resolved.version)
        # A provider KB whose provider ingests takes the document as
        # fetched, and the provider does its own parsing and chunking.
        provider = await self._ingesting_provider(plan.workspace_id, plan.kb_id)
        # v2: the context carries credentials, HTTP, stage reporting and
        # child emission. `registry.host` is `None` on ephemeral registries, and
        # the context degrades honestly rather than pretending — `credential`
        # raises `KeyError` there, exactly as a missing credential would.
        ctx = _IngestContext(
            self._object_store,
            plan.workspace_id,
            plan.kb_id,
            document_id=plan.document_id,
            engine=self._engine,
            host=self._registry.host,
            registry=self._registry,
            block_private=self._block_private,
            heartbeat=heartbeat,
        )
        if provider is not None:
            return await self._ingest_into_provider(plan, provider, source, ctx)
        adapter = await self._adapter(plan.workspace_id, plan.kb_id)

        # A field map turns this document from prose into records. Absent
        # (the default, and every document created before), everything below
        # takes the block path exactly as it did — which is what keeps the
        # structured route additive rather than a change of behaviour.
        #
        # A source may *declare* one instead. A declarative API source's
        # `records:` block is exactly this mapping, authored rather than picked,
        # so it is read off the resolved source when the document itself names
        # none. The document wins, because a user override must beat an author's
        # default; read reflectively for the reason `re_syncable` and
        # `validate_config` are — a Protocol member would be mandatory under
        # `runtime_checkable` and would refuse every source written before it.
        field_map = field_map_from_config(
            plan.source_config.get("field_map")
        ) or _declared_field_map(source)
        # DOM scoping, shared by `url` and by the `crawl` children that
        # inherit it. Read from the document's own config rather than the KB's:
        # one KB legitimately mixes a docs site with a PDF, and a selector that
        # applies to one is meaningless on the other.
        content_selector = str(plan.source_config.get("content_selector") or "").strip()
        exclude_selectors = normalize_exclude_selectors(plan.source_config.get("exclude_selectors"))
        # The KB's block, with this document's own override
        # merged over it. Read before the fetch because it joins the config
        # fingerprint, which decides whether the fetch is worth parsing at all.
        prep = prep_config_from(plan.prep, plan.source_config.get("prep"))
        warnings: list[str] = []
        # Fetch first, in full, and only then decide whether to
        # parse. The two phases used to be one loop; splitting them is what
        # makes the skip worth having, because everything expensive — prep's
        # LLM call, embedding, the upsert — sits *after* the parse. A
        # check placed at the end of a combined loop would have saved the
        # embedding and still paid for the summarize.
        #
        # The cost is that the fetched bodies are held together rather than one
        # at a time. Bounded in practice: `parse_blocks` caps a document at
        # 25 MB, most sources yield exactly one, and multi-document discovery
        # goes through `emit_child`, where each child is its own plan with
        # its own memory.
        fetched: list[tuple[SourceDocument, bytes]] = []
        try:
            return await self._ingest_fetched(
                plan,
                ctx=ctx,
                source=source,
                resolved_version=resolved.version,
                adapter=adapter,
                fetched=fetched,
                field_map=field_map,
                content_selector=content_selector,
                exclude_selectors=exclude_selectors,
                prep=prep,
                warnings=warnings,
            )
        finally:
            # A copy a source fetched for this attempt is transient. The
            # next attempt fetches again, and the document's own original (an
            # upload's `content_ref`) is the KB store's to delete at a terminal
            # state, so it is the one ref this leaves alone.
            own = plan.source_config.get("content_ref")
            await self._delete_objects(
                [doc.content_ref for doc, _ in fetched if doc.content_ref != own]
            )

    async def _delete_objects(self, refs: "Sequence[object]") -> None:
        """Best-effort: a blob left behind is the object-store GC's to sweep,
        and never a reason to fail an ingest whose real work is done."""
        for ref in refs:
            if not ref:
                continue
            try:
                await self._object_store.delete(str(ref))
            except Exception:
                logger.warning("could not delete transient object %s", ref, exc_info=True)

    async def _ingest_fetched(  # noqa: C901
        self,
        plan: IngestPlan,
        *,
        ctx: "_IngestContext",
        source: Any,
        resolved_version: int,
        adapter: VectorStoreAdapter,
        fetched: list[tuple[SourceDocument, bytes]],
        field_map: "FieldMap | None",
        content_selector: str,
        exclude_selectors: list[str],
        prep: "PrepConfig",
        warnings: list[str],
    ) -> IngestResult:
        """Fetch → reconcile → skip-or-parse → write. Split out of `ingest` only
        so the transient fetched copies are cleaned up on every way out of it;
        `fetched` is the caller's list, filled here, for exactly that reason."""
        from tamtree_nodes.knowledge.chunking import (
            Block,
            ChunkPiece,
            chunk_records,
            extract_title,
            is_html,
            record_format,
            scope_html,
        )
        from tamtree_nodes.prep import redact_blocks, redact_metadata

        pieces: list[ChunkPiece] = []
        # The document-level facts every chunk carries. Built as the
        # first fetched document is parsed, because that is where a title
        # can be read from the content itself.
        doc_metadata: dict[str, Any] = {}
        # What preparation itself has to say about the document — a
        # summary held as an abstract, the per-kind redaction counts. Merged
        # into the document metadata every chunk carries.
        prepared_metadata: dict[str, Any] = {}
        title = plan.title
        await ctx.report_stage(STAGE_FETCHING)
        iterator = await source.fetch(plan.source_config, ctx)
        async for doc in iterator:
            # `fetch` must yield *fetched* documents: the pipeline parses and
            # chunks them right here, so there is nothing to defer to. The
            # discovered shape exists for `emit_child`, whose rows a later
            # per-child ingest picks up — saying so plainly beats a `get_bytes(None)`
            # further down, which is what a source author would otherwise debug.
            if doc.content_ref is None:
                raise RuntimeError(
                    f"source yielded {doc.uri!r} with no content_ref; `fetch` must return fetched "
                    "documents — use `ctx.emit_child` to record something discovered but unread"
                )
            # Per document, not just at the stage boundary: a source yielding
            # many parts spends the whole fetch inside this one loop, and the
            # `fetching` beat fired before it started.
            ctx.beat()
            data = await self._object_store.get_bytes(doc.content_ref)
            if data is None:
                raise RuntimeError(f"content {doc.content_ref!r} missing from the object store")
            fetched.append((doc, data))

        # Whatever the source chose to say about its own run — files a glob
        # walk skipped, an object a listing passed over. Merged here rather than
        # written by the context so one `_record_warning` call owns the field,
        # and placed first because a note about *what was fetched* reads ahead of
        # one about how it was parsed.
        warnings.extend(ctx.warnings)

        # Reconcile the children before anything else can return early.
        # A source that emitted any is telling us what exists *now*, so a child
        # it did not re-emit no longer does. Runs only on a clean fetch — a
        # discovery that raised half-way would otherwise prune the pages it had
        # not reached yet.
        await self._prune_children(plan, ctx.emitted_uris, adapter)

        content_hash = _content_hash(fetched, ctx.emitted_uris)
        # The KB's pipeline, or `None` for the built-in stages.
        pipeline = parse_pipeline(plan.pipeline)
        pctx = self._pipeline_context(plan, ctx, warnings)
        fingerprint = _config_fingerprint(
            plan, source_version=resolved_version, prep=prep, pipeline=pipeline
        )
        # A stored hash of `''` means "nothing recorded" — a document last
        # ingested before — and never matches, so its next sync takes the
        # full path once and records both. That is the whole backfill story.
        if plan.content_hash and (plan.content_hash, plan.config_fingerprint) == (
            content_hash,
            fingerprint,
        ):
            logger.info(
                "kb ingest %s: content and config unchanged, keeping %d chunks",
                plan.document_id,
                plan.chunk_count,
            )
            return IngestResult(
                chunk_count=plan.chunk_count, embed_dim=plan.embed_dim, skipped=True
            )

        await ctx.report_stage(STAGE_PARSING)
        # Resolved once for the whole document, not per fetched part —
        # `redact` is a deployment capability and `code` is a tier check, and
        # both answer the same way for every part of one document.
        redactor = self._redactor(prep, plan.workspace_id)
        for doc, data in fetched:
            # Same reason as the fetch loop: parse, redact, prep and chunk all
            # happen per document inside this body, and the `parsing` beat fired
            # once before any of it.
            ctx.beat()
            # Rows or prose. The record route needs a field map *and* a
            # format it recognises — a mapped document served as `text/html` is
            # not silently reinterpreted, it just takes the prose path, because
            # guessing wrong here costs a whole re-ingest to notice.
            records_as = record_format(doc.mime_type, uri=plan.uri or doc.uri)
            if field_map is not None and records_as is not None:
                # No blocks: a record file has no headings, no pages and no
                # sentences worth respecting, so there is nothing for
                # `extract_title` to read and it falls through to the filename.
                blocks: list[Block] = []
                piece_batch = await asyncio.to_thread(
                    chunk_records,
                    data,
                    response_format=records_as,
                    field_map=field_map,
                    target_tokens=plan.chunk_target_tokens,
                    where=doc.uri or "document",
                )
                # Redaction applies here *after* mapping rather than
                # before, and equivalently: `records_to_pieces` packs whole
                # records and never splits one mid-value, so no pattern can
                # straddle a piece boundary the way it could between chunks of
                # prose. Metadata values are redacted too — a field map can pull
                # an email into a filterable attribute.
                if redactor is not None:
                    piece_batch = [
                        ChunkPiece(
                            text=await redactor(piece.text),
                            metadata=await redact_metadata(piece.metadata, redactor),
                        )
                        for piece in piece_batch
                    ]
            else:
                # Blocks rather than one flat string, so a piece can carry
                # the heading it sits under or the page it came from.
                # `parse_document` is still there and still the thing
                # `chunk_text` was written for — nothing was replaced, a second
                # path was added beside it.
                # Narrow the page before parsing it. Applied here
                # rather than inside `parse_blocks` so the "matched nothing"
                # warning has somewhere to go — a parser that returns blocks has
                # no channel for "I did something other than what you asked".
                if is_html(doc.mime_type) and (content_selector or exclude_selectors):
                    # Same reason as the parse below: a selector walk over a
                    # large DOM is sync CPU, and it runs before the parse rather
                    # than instead of it.
                    scoped, warning = await asyncio.to_thread(
                        scope_html,
                        data.decode("utf-8", errors="replace"),
                        content_selector=content_selector,
                        exclude_selectors=exclude_selectors,
                    )
                    data = scoped.encode("utf-8")
                    if warning:
                        warnings.append(warning)
                # Off the event loop. `pdf_blocks` is synchronous
                # pypdf, and on a several-thousand-page manual it is minutes of
                # pure CPU during which this worker's loop runs *nothing* —
                # including the heartbeats just added, which is
                # what made those two decorative on their own.
                #
                # At the call site rather than inside `parse_blocks` so
                # `packages/nodes` stays sync-agnostic and the `knowledge_upsert`
                # node path is unaffected.
                blocks = await self._parse(pipeline, pctx, data, doc, warnings)
                # Redact the *blocks*, before prep and before
                # chunking. Before prep so a raw secret never reaches a remote
                # summarizer or a user's script; before chunking so a value
                # cannot survive by straddling a chunk boundary.
                if redactor is not None:
                    blocks = await redact_blocks(blocks, redactor)
                if prep.mode != "none":
                    await ctx.report_stage(STAGE_PREPARING)
                    blocks, prep_metadata = await self._prepare(
                        plan, prep, blocks, doc, redactor=redactor
                    )
                    prepared_metadata.update(prep_metadata)
                # Also off the loop: splitting a manual into several thousand
                # overlapping pieces is the second-heaviest sync step here, and
                # it sits between the parse and the embed with no await of its
                # own to yield on.
                piece_batch = await self._chunk(pipeline, blocks, plan, doc, data, warnings)
            if not doc_metadata:
                # An author-set title always wins: extraction is a fallback for
                # a document nobody has named, never a correction of one.
                title = title or extract_title(
                    blocks,
                    uri=_nameable_uri(plan),
                    filename=str(doc.metadata.get("filename") or ""),
                )
                doc_metadata = _document_metadata(plan, doc, title)
            pieces.extend(piece_batch)

        # What preparation produced, onto every chunk. `redactions` is
        # counts only — never a value — so a user can see that three emails were
        # removed without the store holding one of them.
        doc_metadata.update(prepared_metadata)
        if redactor is not None and redactor.counts:
            doc_metadata["redactions"] = dict(sorted(redactor.counts.items()))
            await self._record_redaction_event(plan, redactor)

        # The KB's enrichers, in order, after chunking. `prep`
        # already ran on the whole document above; these see the chunks.
        if pipeline is not None and pipeline.enrichers and pieces:
            pieces = await self._enrich(pipeline, pctx, plan, title, doc_metadata, pieces, warnings)

        # Reingest is idempotent: replace this document's chunks wholesale.
        if not pieces:
            await adapter.delete(plan.workspace_id, plan.kb_id, document_id=plan.document_id)
            # Recorded even though nothing was indexed: "these bytes under this
            # config produce no chunks" is a real result, and re-deriving it
            # every sync would re-parse the document forever.
            await self._record_sync_state(plan, content_hash, fingerprint)
            await self._record_warning(plan, warnings)
            return IngestResult(chunk_count=0, embed_dim=0)

        # Resolve → drift guard → embed → replace → stamp → ledger, all
        # behind `ChunkWriter` and shared with the `knowledge_upsert` node. The
        # stage reports stay here because they are this pipeline's vocabulary —
        # a workflow write has no document row to narrate progress on.
        stored = await self._writer.write(
            adapter=adapter,
            workspace_id=plan.workspace_id,
            kb_id=plan.kb_id,
            document_id=plan.document_id,
            pieces=pieces,
            doc_metadata=doc_metadata,
            embed_profile=plan.embed_profile,
            embed_model=plan.embed_model,
            ledger_node_id=f"kb-ingest:{plan.document_id}",
            report_stage=_ingest_stage_reporter(ctx),
            # The raw callable as well as the reporter: the tail's stages are
            # the long ones, so the beat has to reach inside its loops, not only
            # the boundaries `report_stage` already covers.
            heartbeat=ctx.beat,
        )
        if title and title != plan.title:
            await self._record_title(plan, title)
        # Last, and only on the path where chunks actually landed: recording a
        # hash for an ingest that failed after this point would let the next
        # sync skip a document whose vectors were never stored.
        await self._record_sync_state(plan, content_hash, fingerprint)
        await self._record_warning(plan, warnings)
        return IngestResult(chunk_count=stored.chunk_count, embed_dim=stored.embed_dim)

    def _pipeline_context(
        self, plan: IngestPlan, ctx: "_IngestContext", warnings: list[str]
    ) -> ServerPipelineContext:
        """What a pipeline stage reaches the platform through."""

        async def complete(prompt: str, profile: str, system: str) -> str:
            from tamtree_ai.retrieval.summarize import summarize_document

            resolved = await self._models.resolve_profile(plan.workspace_id, profile or None)
            if resolved is None:
                raise RuntimeError(f"model profile {profile!r} not found")
            result = await summarize_document(
                resolved, prompt, prompt=system or "Follow the instructions exactly."
            )
            await self._ledger_prep(plan, resolved, result)
            return result.text

        return ServerPipelineContext(
            workspace_id=plan.workspace_id,
            kb_id=plan.kb_id,
            host=self._registry.host,
            report=ctx.report_stage,
            warn=warnings.append,
            complete=complete,
        )

    async def _parse(
        self,
        pipeline: KbPipeline | None,
        pctx: ServerPipelineContext,
        data: bytes,
        doc: SourceDocument,
        warnings: list[str],
    ) -> "list[Block]":
        """The KB's parser, or the built-in for the mime type (fallback)."""
        from tamtree_nodes.knowledge.chunking import parse_blocks

        async def builtin() -> "list[Block]":
            # Off the event loop: pypdf on a long manual is minutes
            # of CPU during which nothing else on this loop would run.
            return await asyncio.to_thread(parse_blocks, data, doc.mime_type)

        if pipeline is None or pipeline.parser is None:
            return await builtin()
        ref = pipeline.parser
        parser = self._registry.document_parsers().get(ref.name)
        if parser is None:
            return await self._missing_stage("parser", ref.name, pipeline, builtin, warnings)
        filename = str(doc.metadata.get("filename") or doc.uri)
        return await run_stage(
            kind="parser",
            name=ref.name,
            call=lambda: parser.parse(data, doc.mime_type, filename, pctx),
            fallback=builtin,
            on_error=pipeline.on_error,
            warnings=warnings,
        )

    async def _chunk(
        self,
        pipeline: KbPipeline | None,
        blocks: "list[Block]",
        plan: IngestPlan,
        doc: SourceDocument,
        data: bytes,
        warnings: list[str],
    ) -> list[Any]:
        """The KB's chunker, or `chunk_strategy` through the built-in."""
        from tamtree_nodes.knowledge.chunking import chunk_document
        from tamtree_plugin_sdk.pipeline import ChunkerConfig

        async def builtin() -> list[Any]:
            # Also off the loop: splitting a manual into several thousand
            # overlapping pieces is CPU with no await of its own to yield on.
            return await asyncio.to_thread(
                chunk_document,
                blocks,
                strategy=plan.chunk_strategy,
                target_tokens=plan.chunk_target_tokens,
                overlap_pct=plan.chunk_overlap_pct,
                mime_type=doc.mime_type,
            )

        if pipeline is None or pipeline.chunker is None:
            return await builtin()
        ref = pipeline.chunker
        chunker = self._registry.chunkers().get(ref.name)
        if chunker is None:
            return await self._missing_stage("chunker", ref.name, pipeline, builtin, warnings)
        config = ChunkerConfig(
            target_tokens=plan.chunk_target_tokens,
            overlap_pct=plan.chunk_overlap_pct,
            mime_type=doc.mime_type,
            params=dict(ref.params),
            source=data,
        )

        async def call() -> list[Any]:
            return list(await chunker.chunk(blocks, config))

        return await run_stage(
            kind="chunker",
            name=ref.name,
            call=call,
            fallback=builtin,
            on_error=pipeline.on_error,
            warnings=warnings,
        )

    async def _enrich(
        self,
        pipeline: KbPipeline,
        pctx: ServerPipelineContext,
        plan: IngestPlan,
        title: str,
        doc_metadata: dict[str, Any],
        pieces: list[Any],
        warnings: list[str],
    ) -> list[Any]:
        """Each enricher in order; under `fallback` a failing one is skipped."""
        from tamtree_plugin_sdk.pipeline import ChunkDraft, DocumentInfo

        drafts: list[Any] = [
            piece
            if isinstance(piece, ChunkDraft)
            else ChunkDraft(text=piece.text, metadata=dict(piece.metadata))
            for piece in pieces
        ]
        info = DocumentInfo(
            document_id=plan.document_id,
            title=title,
            uri=plan.uri,
            metadata=dict(doc_metadata),
        )
        enrichers = self._registry.chunk_enrichers()
        for ref in pipeline.enrichers:
            current = list(drafts)

            async def unchanged(current: list[Any] = current) -> list[Any]:
                return current

            enricher = enrichers.get(ref.name)
            if enricher is None:
                drafts = await self._missing_stage(
                    "enricher", ref.name, pipeline, unchanged, warnings, note="skipped it"
                )
                continue

            async def call(
                enricher: Any = enricher,
                current: list[Any] = current,
                params: dict[str, Any] = ref.params,
            ) -> list[Any]:
                return list(await enricher.enrich(info, list(current), pctx, dict(params)))

            drafts = await run_stage(
                kind="enricher",
                name=ref.name,
                call=call,
                fallback=unchanged,
                on_error=pipeline.on_error,
                warnings=warnings,
                fallback_note="skipped it",
            )
        return drafts

    async def _missing_stage[T](
        self,
        kind: str,
        name: str,
        pipeline: KbPipeline,
        fallback: Callable[[], Awaitable[T]],
        warnings: list[str],
        *,
        note: str = "",
    ) -> T:
        """A stage the KB names that this instance does not have — uninstalled,
        or quarantined at boot. The same rule as a failing one."""
        message = f"{kind} {name!r} is not installed on this instance"
        if pipeline.on_error == "fail":
            raise RuntimeError(message)
        warnings.append(f"{message}; {note or f'used the built-in {kind}'}")
        return await fallback()

    def _redactor(self, prep: "PrepConfig", workspace_id: str) -> "Redactor | None":
        """The redaction callable for this ingest, or `None` when it is off.
        Shared with the workflow write path since — see `resolve_redactor`
        for why the detector comes off the registry rather than an import."""
        return resolve_redactor(self._registry, prep, workspace_id)

    async def _record_redaction_event(self, plan: IngestPlan, redactor: "Redactor") -> None:
        """One **unattributed** `guardrail_events` row per redacting ingest.

        Through the same gateway the middleware writes to rather than a bespoke
        INSERT, so ingest redactions appear in the one guardrail log a reviewer
        already reads. `run_id` is `None` — an ingest has no pipeline run, which
        is exactly the case `GuardrailEventRecord.run_id` is optional for, and
        the trust rollup already skips a decision with no run. Versioning's
        `knowledge_upsert` is the attributed counterpart: it runs *inside* a run,
        so its redactions reach `runs.trust_status` for free.

        The detail is counts and kinds, never values — the same rule the
        document metadata follows, and for the same reason: a log that quotes
        the secret it removed has not removed it.

        Best-effort: the chunks are stored and the text is already redacted by
        the time this runs, so losing the row costs an audit entry rather than
        the protection it records.
        """
        from tamtree_kernel.guardrails import GuardrailEventRecord

        from tamtree_server.guardrails.gateway import PgGuardrailGateway

        try:
            await PgGuardrailGateway(self._engine).record_event(
                GuardrailEventRecord(
                    workspace_id=plan.workspace_id,
                    run_id=None,
                    step_id=f"kb-ingest:{plan.document_id}",
                    detector="pii",
                    direction="in",
                    tier="inline",
                    action="redact",
                    detail=f"redacted {redactor.total} span(s): {redactor.summary()}",
                )
            )
        except Exception:
            logger.warning(
                "could not record the redaction event for document %s",
                plan.document_id,
                exc_info=True,
            )

    async def _prepare(
        self,
        plan: IngestPlan,
        prep: "PrepConfig",
        blocks: "list[Block]",
        doc: SourceDocument,
        *,
        redactor: "Redactor | None",
    ) -> "tuple[list[Block], dict[str, Any]]":
        """Run the prep step over a parsed document.

        Returns the blocks to chunk and whatever prep wants on the document's
        metadata. Only the prose path calls this: a field-mapped record file has
        no single text to condense, and summarizing one would destroy the field
        structure the mapping exists to create.
        """
        from tamtree_nodes.knowledge.chunking import Block
        from tamtree_nodes.prep import redact_metadata

        text_in = "\n\n".join(block.text for block in blocks if block.text)
        if not text_in.strip():
            return blocks, {}
        if prep.mode == "summarize":
            summary = await self._summarize(plan, prep, text_in)
            if prep.output == "abstract":
                # The full text is still chunked; the summary rides as document
                # metadata, so every chunk of a long document carries a sentence
                # saying what the whole thing is about.
                return blocks, {"abstract": summary}
            # `replace`: the summary *is* the document now. One block, because
            # the original heading structure describes text that is no longer
            # being indexed.
            return [Block(text=summary)], {}
        if prep.mode == "code":
            prepared, extra = await self._run_code_prep(plan, prep, text_in, doc)
            if redactor is not None:
                # Re-redacted: the script may have reintroduced raw
                # values it read from metadata, and redaction is deterministic
                # and idempotent, so running it twice costs nothing and closes
                # the one hole a user-supplied transform could open.
                prepared = await redactor(prepared)
                extra = await redact_metadata(extra, redactor)
            return [Block(text=prepared)], extra
        return blocks, {}

    async def _summarize(self, plan: IngestPlan, prep: "PrepConfig", text_in: str) -> str:
        from tamtree_ai.retrieval.summarize import summarize_document
        from tamtree_nodes.prep import DEFAULT_SUMMARIZE_PROMPT

        profile = await self._models.resolve_profile(plan.workspace_id, prep.profile or None)
        if profile is None:
            raise RuntimeError(f"the summarize model profile {prep.profile!r} was not found")
        summary = await summarize_document(
            profile, text_in, prompt=prep.prompt or DEFAULT_SUMMARIZE_PROMPT
        )
        await self._ledger_prep(plan, profile, summary)
        return summary.text

    async def _run_code_prep(
        self, plan: IngestPlan, prep: "PrepConfig", text_in: str, doc: SourceDocument
    ) -> "tuple[str, dict[str, Any]]":
        """Run the user's script in the Code-node sandbox.

        **Gated exactly as Code nodes are**: the same
        `is_hosted_profile()` predicate the subprocess runtime checks, never a
        tier name and never a second flag. Keying off the predicate means a
        change to what hosted permits moves both at once.
        """
        from tamtree_nodes.runtime_base import is_hosted_profile
        from tamtree_plugin_sdk.tools import ToolLimits, ToolSpec

        if is_hosted_profile():
            raise RuntimeError(
                "custom code isn't available on this deployment — use a summarize step, "
                "or a dedicated instance"
            )
        runtime = self._registry.tools().get("subprocess")
        if runtime is None:
            raise RuntimeError("custom code isn't configured on this deployment")
        result = await runtime.execute(  # type: ignore[attr-defined]
            ToolSpec(id=f"kb-prep:{plan.document_id}", kind="code"),
            {
                "language": "python",
                "code": prep.script,
                # One item, shaped as the spec says: `{text, metadata, mime}` in,
                # `{text, metadata}` out. The Code node's own item shape would
                # have made a prep script a flow script, which is a different
                # thing to learn for a different job.
                "items": [
                    {
                        "json": {
                            "text": text_in,
                            "metadata": dict(doc.metadata),
                            "mime": doc.mime_type,
                        }
                    }
                ],
                "inputs": {},
                "workspace_id": plan.workspace_id,
            },
            workspace_id=plan.workspace_id,
            idempotency_key=None,
            limits=ToolLimits(timeout_s=_PREP_CODE_TIMEOUT_S),
        )
        if not result.ok:
            raise RuntimeError(f"the content preparation script failed: {result.error}")
        items = (result.output or {}).get("items") or []
        first = items[0] if items and isinstance(items[0], dict) else {}
        payload = first.get("json") if isinstance(first.get("json"), dict) else first
        prepared = payload.get("text") if isinstance(payload, dict) else None
        if not isinstance(prepared, str):
            raise RuntimeError(
                "the content preparation script must return one item with a `text` string"
            )
        extra = payload.get("metadata") if isinstance(payload, dict) else None
        return prepared, dict(extra) if isinstance(extra, dict) else {}

    async def _ledger_prep(self, plan: IngestPlan, profile: Any, summary: Any) -> None:
        """Spend for the summarize call (BC "Cost"), beside the embedding row.

        `node_id` is `kb-prep:{document_id}` — distinct from `kb-ingest:` so the
        two costs of one ingest stay separable, and unique per document so the
        writers' `IS NOT DISTINCT FROM` dedupe holds across the activity's
        retries exactly as it does for embeddings.
        """
        if not summary.prompt_tokens and not summary.completion_tokens:
            return
        provider = str(profile.get("provider") or "")
        model = str(profile.get("model") or "")
        try:
            cost = await self._prep_cost(provider, model, summary)
            async with self._engine.begin() as conn:
                await set_tenant(conn, plan.workspace_id)
                await conn.execute(
                    text(
                        "INSERT INTO usage_ledger (workspace_id, run_id, node_id,"
                        " provider, model, tokens_in, tokens_out, cost_usd)"
                        " SELECT :ws, NULL, :node_id, :provider, :model, :tin, :tout, :cost"
                        " WHERE NOT EXISTS (SELECT 1 FROM usage_ledger"
                        " WHERE run_id IS NULL AND node_id = :node_id"
                        " AND workspace_id = :ws)"
                    ),
                    {
                        "ws": plan.workspace_id,
                        "node_id": f"kb-prep:{plan.document_id}",
                        "provider": provider,
                        "model": model,
                        "tin": summary.prompt_tokens,
                        "tout": summary.completion_tokens,
                        "cost": cost,
                    },
                )
        except Exception:
            logger.warning(
                "could not ledger prep spend for document %s", plan.document_id, exc_info=True
            )

    async def _prep_cost(self, provider: str, model: str, summary: Any) -> Decimal:
        """Priced exactly as embedding spend is, but with output tokens: a
        summarize call bills both directions, and writing 0 out would understate
        the more expensive half."""
        from tamtree_ai.providers.pricing import step_cost_usd

        rates = await self._models.resolve_pricing(provider, model)
        if rates is None:
            return Decimal(0)
        return step_cost_usd(
            summary.prompt_tokens,
            summary.completion_tokens,
            input_per_1k=rates["input_per_1k"],
            output_per_1k=rates["output_per_1k"],
        )

    async def _record_warning(self, plan: IngestPlan, warnings: "Sequence[str]") -> None:
        """Write (or clear) the document's advisory note.

        Always written, including when empty: a selector fixed since the last
        sync must stop warning, and a warning that outlives its cause is worse
        than none because it teaches people to ignore the field.
        """
        async with self._engine.begin() as conn:
            await set_tenant(conn, plan.workspace_id)
            await conn.execute(
                text(
                    "UPDATE kb_documents SET warning = :warning, updated_at = now()"
                    " WHERE id = :doc AND workspace_id = :ws"
                ),
                {
                    "warning": " ".join(warnings)[:_MAX_WARNING_LEN],
                    "doc": plan.document_id,
                    "ws": plan.workspace_id,
                },
            )

    async def _prune_children(
        self, plan: IngestPlan, emitted: "Sequence[str]", adapter: VectorStoreAdapter
    ) -> None:
        """Delete children this discovery run did not re-emit.

        A crawl whose sitemap dropped a page must drop the document too, or the
        KB keeps answering from a page that no longer exists — the failure mode
        is a confidently-cited dead link, which is worse than a gap.

        Vectors go before rows: a row deleted first would leave chunks nothing
        points at, and the KB would keep retrieving them. The reverse leaves at
        worst an orphaned vector that the next `adapter.delete` for that document
        clears.

        Deliberately a no-op when nothing was emitted, which is every non-
        discovery source. Prune-on-empty would be the more literal reading of
        "reconcile", but it would mean any source that stopped emitting — a
        transient sitemap 404 that still parsed — silently emptied its own KB.
        A crawl that genuinely finds zero pages leaves its children in place and
        each one then fails or 404s on its own next sync, which surfaces the
        problem without destroying anything.
        """
        if not emitted:
            return
        async with self._engine.begin() as conn:
            await set_tenant(conn, plan.workspace_id)
            stale = (
                await conn.execute(
                    text(
                        "SELECT id, source_config FROM kb_documents"
                        " WHERE workspace_id = :ws AND kb_id = :kb"
                        "   AND parent_document_id = :parent"
                        "   AND uri <> ALL(:kept)"
                    ),
                    {
                        "ws": plan.workspace_id,
                        "kb": plan.kb_id,
                        "parent": plan.document_id,
                        "kept": list(emitted),
                    },
                )
            ).all()
        if not stale:
            return
        for row in stale:
            child_id = str(row.id)
            await adapter.delete(plan.workspace_id, plan.kb_id, document_id=child_id)
            # A fetched child still waiting to be ingested holds its bytes; the
            # row is going, so they go too (no originals left behind).
            await self._delete_objects([_as_dict(row.source_config).get("content_ref")])
        async with self._engine.begin() as conn:
            await set_tenant(conn, plan.workspace_id)
            await conn.execute(
                text("DELETE FROM kb_documents WHERE workspace_id = :ws AND id = ANY(:ids)"),
                {"ws": plan.workspace_id, "ids": [str(row.id) for row in stale]},
            )
        logger.info(
            "kb ingest %s: pruned %d child document(s) no longer at the source",
            plan.document_id,
            len(stale),
        )

    async def _record_sync_state(
        self, plan: IngestPlan, content_hash: str, fingerprint: str
    ) -> None:
        """Store what this ingest fetched and under what config, so the
        next sweep can skip an unchanged document before parsing it.

        Not best-effort: these two values are what the skip is decided on, so a
        silent failure here would cost a full re-ingest every sync rather than
        corrupting anything — but it would do so invisibly, which is worse than
        raising and retrying the activity.
        """
        async with self._engine.begin() as conn:
            await set_tenant(conn, plan.workspace_id)
            await conn.execute(
                text(
                    "UPDATE kb_documents SET content_hash = :hash,"
                    " config_fingerprint = :fingerprint, updated_at = now()"
                    " WHERE id = :doc AND workspace_id = :ws"
                ),
                {
                    "hash": content_hash,
                    "fingerprint": fingerprint,
                    "doc": plan.document_id,
                    "ws": plan.workspace_id,
                },
            )

    async def _ledger_embedding(self, plan: IngestPlan, batch: Any) -> None:
        """One `usage_ledger` row per document ingest.

        `run_id` is NULL — ingestion has no pipeline run, which is what
        migration 0075 relaxes the column for — and `node_id` is
        `kb-ingest:{document_id}`, unique per document, which is what makes the
        writers' `IS NOT DISTINCT FROM` dedupe guard hold across the ingest
        activity's three retries.

        Delegated to `ChunkWriter` now, and kept as a method because the
        ledger's shape is what a caller reasons about here: an attributed
        `kb-upsert:` row and an unattributed `kb-ingest:` one are the same
        machinery differing in one argument.
        """
        await self._writer.ledger_embedding(
            plan.workspace_id, batch, node_id=f"kb-ingest:{plan.document_id}", run_id=None
        )

    async def _record_title(self, plan: IngestPlan, title: str) -> None:
        """Persist an extracted title onto the document row.

        Best-effort, like `report_stage` and `_record_source_version`: a title is
        a display convenience and never worth losing an ingest whose chunks are
        already written. Truncated because it lands in a UI table cell, and a
        document whose first heading is a paragraph should not widen it.
        """
        try:
            async with self._engine.begin() as conn:
                await set_tenant(conn, plan.workspace_id)
                await conn.execute(
                    text(
                        "UPDATE kb_documents SET title = :title, updated_at = now()"
                        " WHERE id = :doc AND workspace_id = :ws"
                    ),
                    {
                        "title": title[:_MAX_TITLE_LEN],
                        "doc": plan.document_id,
                        "ws": plan.workspace_id,
                    },
                )
        except Exception:
            logger.warning(
                "could not record title for document %s", plan.document_id, exc_info=True
            )
