"""P9.1 (D-K11) the write path into a knowledge base, and the one thing both
routes into it share.

Two callers, one tail. The built-in ingest (`ServerIngestor`) fetches, parses and
prepares a document and then has to embed the pieces and store them; the
`tamtree.knowledge_upsert` node arrives with the text already in hand and needs
exactly the same tail. `ChunkWriter` is that tail — resolve the embedding
profile, refuse a drifted knowledge base, embed, replace the document's chunks,
stamp the provenance, ledger the spend — extracted rather than written twice,
because two implementations of "what a chunk of this KB is" is how indexing and
retrieval come to disagree about the vector space.

`KnowledgeIndexService` is the node-facing half above it: doc_key idempotency,
the workflow provenance a KB reads back in P9.3, redaction (D-K16) and the
content-hash skip. `EngineIndexer` adapts it to the SDK's `Indexer` seam, the
way `EngineRetriever` adapts the retrieval service.

**There is deliberately nothing here that takes an embedding model or a store**
(D-K17). Every entry point names a `kb_id` and reads both from the knowledge
base, so a workflow cannot pair a model with a store of its own choosing — which
is what makes the drift guard below sufficient rather than one check among
several.
"""

import hashlib
import inspect
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import ModelResolver
from tamtree_kernel import PluginRegistry
from tamtree_kernel.errors import RunError, TamtreeRunError
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk.indexing import IndexedItem, IndexItem, IndexResult
from tamtree_plugin_sdk.vectorstore import (
    Chunk,
    CollectionWidthError,
    DocumentPrunable,
    VectorStoreAdapter,
)

from tamtree_server.db.tenant import set_tenant
from tamtree_server.knowledge_errors import (
    EMBEDDING_DRIFT,
    PII_DETECTOR_MISSING,
    PROFILE_MISSING,
    as_knowledge_error,
    knowledge_error,
)
from tamtree_server.knowledge_generations import (
    ACTIVE,
    Generation,
    ensure_index,
    generation_targets,
    write_generation,
)
from tamtree_server.knowledge_retrieval import (
    KnowledgeBaseDraftError,
    KnowledgeBaseNotFoundError,
    KnowledgeBaseReadOnlyError,
    KnowledgeBaseUnboundError,
)
from tamtree_server.telemetry import record_soft_failure
from tamtree_server.vector_store_resolution import resolve_kb_adapter

if TYPE_CHECKING:
    from tamtree_nodes.chunking import ChunkPiece
    from tamtree_nodes.prep import PrepConfig, Redactor
    from tamtree_plugin_sdk.pipeline import ChunkDraft

logger = logging.getLogger(__name__)

__all__ = [
    "STAGE_EMBEDDING",
    "STAGE_INDEXING",
    "ChunkWriter",
    "EmbeddingDriftError",
    "EngineIndexer",
    "KnowledgeIndexService",
    "StoredChunks",
    "guard_embedding_drift",
    "resolve_redactor",
]

#: The stages the shared tail passes through (D-K6). They live here rather than
#: with the ingest pipeline's other stage names because this is the code that
#: reaches them — the fetch/parse/prepare stages belong to the pipeline above,
#: which is the only thing that performs them.
STAGE_EMBEDDING = "embedding"
STAGE_INDEXING = "indexing"

#: The source kind a workflow-written document carries. Not an enum value
#: anywhere — `source_kind` became a free string in P7.2 so a declarative source
#: could name itself — but it is the one string P9.3's "fed by workflow" chip and
#: the doc_key unique index (0081) both key off, so it lives in one place.
WORKFLOW_SOURCE_KIND = "workflow"

_MAX_ERROR_LEN = 500
_MAX_TITLE_LEN = 300
#: How much of a doc_key we keep when deriving one from the text. A sha256
#: prefix, because the key lands in a jsonb field that gets read by eye in the
#: documents table, and 64 hex characters of it would be unreadable for no gain.
_DERIVED_KEY_LEN = 32


def _document_deleted() -> TamtreeRunError:
    """The document was deleted while it was being indexed (1.2). Nobody reads
    this one — its row is gone — so it only has to stop the pass cleanly."""
    return TamtreeRunError.of(
        "resource.missing", "This document was deleted while it was being indexed."
    )


class EmbeddingDriftError(TamtreeRunError):
    """The KB's vectors were produced by a different model than this write
    would use (P3.4).

    Coded `workflow.embedding_drift` (knowledge indexing 1.1), so the activity
    boundary keeps its sentence for the document's `error` instead of replacing
    it with the generic platform one — which is what happened while this was a
    bare `RuntimeError`. Its own type because the fix is a specific user action,
    re-indexing the knowledge base, that no retry could achieve.
    """

    def __init__(self, message: str) -> None:
        super().__init__(RunError.of(EMBEDDING_DRIFT, message))


def guard_embedding_drift(embed_model: str, profile: dict[str, Any]) -> None:
    """Refuse a write that would mix two embedding spaces in one KB.

    `embed_dim` alone has never been enough. A width change is caught anyway —
    the adapter's width filter drops the old rows — but that is the *harmless*
    case, loud and self-correcting. The dangerous one is two models of the same
    width: their vectors live in unrelated spaces, so retrieval keeps working,
    keeps returning results, and the results are noise. Nothing surfaces it
    because nothing errors.

    Silent when the KB has recorded nothing yet (a new KB, or one last written
    before P3.4), so an existing knowledge base is unguarded until its next
    successful write and guarded from then on — without inventing a fact about
    vectors nobody can re-derive.

    This is the whole of D-K17's enforcement, which is why it is worth stating
    plainly: because no caller can name a model or a store, guarding the KB's
    recorded pair guards every path that writes vectors.
    """
    if not embed_model:
        return
    resolved = f"{profile.get('provider', '')}/{profile.get('model', '')}"
    if resolved == embed_model:
        return
    raise EmbeddingDriftError(
        f"Embedding model changed (was {embed_model}, now {resolved})."
        " Re-index this knowledge base to switch models."
    )


def _detector_redactor(detector: Any, workspace_id: str) -> Any:
    """Adapt a `GuardrailDetector` to a plain `str -> str` redaction call.

    The detector's own contract is `check(text, ctx) -> DetectorVerdict`, which
    is the shape the middleware wants and an awkward one to call from a walk.
    This keeps that shape as the single implementation and gives the caller the
    one thing it needs — the redacted text — rather than duplicating the regexes
    here, which D-K16 forbids in as many words.

    A verdict that is not a redaction returns the text unchanged: `allow` means
    the detector found nothing, and any other action belongs to the runtime
    guardrail tier, which is a different decision from "clean this before we
    store it".
    """
    from tamtree_plugin_sdk.extensions import GuardrailContext

    async def redact_one(text_in: str) -> str:
        verdict = await detector.check(
            text_in, GuardrailContext(workspace_id=workspace_id, direction="in")
        )
        return str(verdict.redacted_text or text_in)

    return redact_one


def resolve_redactor(
    registry: PluginRegistry, prep: "PrepConfig", workspace_id: str
) -> "Redactor | None":
    """The redaction callable for this write, or `None` when it is off.

    The `pii` detector comes from the **registry**, not an import:
    `tamtree-server` does not depend on `tamtree-guardrails`, and the registry is
    the one path core resolves an extension family through — the same choice
    `policies_api.preview_policy` makes and documents.

    A deployment with no detector installed and `redact` switched on is a hard
    failure, deliberately. The alternative is indexing the secrets the user just
    asked to have removed and reporting success, which is the one outcome nobody
    would accept if they could see it.
    """
    from tamtree_nodes.prep import Redactor

    if not prep.redact:
        return None
    detector = registry.guardrails().get("pii")
    if detector is None:
        raise knowledge_error(
            PII_DETECTOR_MISSING,
            "This knowledge base asks for sensitive data to be redacted, but no PII "
            "detector is installed on this deployment — install the guardrails pack "
            "or turn redaction off",
        )
    return Redactor(redact_one=_detector_redactor(detector, workspace_id))


@dataclass(frozen=True)
class StoredChunks:
    chunk_count: int
    embed_dim: int
    token_count: int = 0


#: Namespace for `chunk_id`. Fixed: changing it would give every chunk a new id
#: on its next write, which is harmless, but pointless.
_CHUNK_NS = uuid.UUID("7d1b5f3e-2c55-4d43-9b0b-6a8f6c1e5a21")

#: Points per `upsert` request (1.7). A few hundred keeps one request well under
#: the stores' body limits for 1k-3k wide vectors, and beats between them.
UPSERT_BATCH = 256


def chunk_id(document_id: str, ordinal: int, text_: str) -> str:
    """A chunk's id, from its document, its position and its text (1.7).

    Deterministic, so writing the same document twice names the same chunks:
    a retried upsert overwrites instead of adding, and `delete_document_except`
    can keep exactly what was just written. The text is in it so that a chunk
    whose content changed is a new chunk, not an overwrite of the old one's id
    by different words."""
    digest = hashlib.sha256(text_.encode("utf-8")).hexdigest()[:16]
    return str(uuid.uuid5(_CHUNK_NS, f"{document_id}:{ordinal}:{digest}"))


async def _upsert_with_heartbeat(
    adapter: VectorStoreAdapter,
    workspace_id: str,
    kb_id: str,
    chunks: list[Chunk],
    *,
    heartbeat: Callable[[], None] | None,
) -> None:
    """`adapter.upsert(...)`, beating per batch if this adapter can (W3).

    Reflective by design, for the reason `_declared_field_map` is: `heartbeat`
    is **not** on the `VectorStoreAdapter` Protocol, and it must not go on it.
    Under `runtime_checkable` a Protocol member is mandatory, so adding one
    would refuse every vector store written before it — including out-of-tree
    ones this repo cannot update, which is exactly what vendor neutrality (BC5)
    exists to prevent.

    So the built-in pgvector adapter, which is where the per-chunk loop lived
    and where the fix landed, takes the callable and beats per batch; an adapter
    that has never heard of it is called exactly as before and the beats around
    this call still cover it.
    """
    # 1.7: in batches, beating between them, so one large document is many
    # bounded requests rather than one that a store's body limit refuses.
    if len(chunks) > UPSERT_BATCH:
        for start in range(0, len(chunks), UPSERT_BATCH):
            await _upsert_with_heartbeat(
                adapter,
                workspace_id,
                kb_id,
                chunks[start : start + UPSERT_BATCH],
                heartbeat=heartbeat,
            )
            if heartbeat is not None:
                heartbeat()
        return
    if heartbeat is not None:
        try:
            accepts = "heartbeat" in inspect.signature(adapter.upsert).parameters
        except (TypeError, ValueError):
            # A C-implemented or otherwise unintrospectable callable. Not an
            # error: the answer is simply "no", the same as for an adapter that
            # never declared the parameter.
            accepts = False
        if accepts:
            await adapter.upsert(workspace_id, kb_id, chunks, heartbeat=heartbeat)  # type: ignore[call-arg]
            return
    await adapter.upsert(workspace_id, kb_id, chunks)


class ChunkWriter:
    """Embed a document's pieces and replace its chunks — the shared tail.

    Every caller reaches it with a `kb_id` already resolved, so the profile, the
    recorded embedding model and the store are all the knowledge base's. Nothing
    here takes a model name or a store name as an argument, and that is the
    invariant rather than a convenience: it is what makes the drift guard total.

    knowledge-plugins A4 (ADR D1): the store is the only place a chunk lands.
    Tamtree keeps what it needs to *describe* the document — how many chunks,
    roughly how many tokens, which metadata key names it carries — on the
    `kb_documents` row, and never the text, the values or the vectors.
    """

    def __init__(
        self, *, engine: AsyncEngine, registry: PluginRegistry, models: ModelResolver
    ) -> None:
        self._engine = engine
        self._registry = registry
        self._models = models

    async def write(self, **kwargs: Any) -> StoredChunks:
        """`_write`, with what went wrong put in words a reader of the document's
        error can act on (knowledge indexing 1.1): a store's refusal or outage,
        and the chunker's own errors, become coded `TamtreeRunError`s that the
        activity boundary passes through rather than sanitizes. Anything it does
        not recognize is re-raised untouched, for the kernel's classifier."""
        try:
            return await self._write(**kwargs)
        except Exception as error:
            coded = as_knowledge_error(error)
            if coded is None:
                raise
            raise coded from error

    async def _write(
        self,
        *,
        adapter: VectorStoreAdapter,
        workspace_id: str,
        kb_id: str,
        document_id: str,
        pieces: "Sequence[ChunkPiece | ChunkDraft]",
        doc_metadata: dict[str, Any],
        embed_profile: str,
        embed_model: str,
        ledger_node_id: str,
        run_id: str | None = None,
        report_stage: Callable[[str], Awaitable[None]] | None = None,
        heartbeat: Callable[[], None] | None = None,
        report_progress: Callable[[int, int], Awaitable[None]] | None = None,
    ) -> StoredChunks:
        """Resolve → guard → embed → replace → record. In that order, and the
        order is load-bearing: the guard runs before the embedding call so a
        drifted KB never pays for vectors it is about to refuse to store, and the
        provenance is stamped only once the vectors have actually landed.

        `heartbeat` is the ingest activity's, handed down the `Ingestor` seam
        (§6.5). It is separate from `report_stage` — which beats too, via the
        ingest context — because the stages here are the long ones: embedding a
        few thousand chunks blows the 90 s heartbeat window inside a single
        stage, so the beat has to reach *inside* the loops, not just their
        boundaries. `None` on the `knowledge_upsert` node path, which runs under
        a pipeline activity with its own heartbeat.
        """
        from tamtree_ai.embeddings import embed_texts
        from tamtree_ai.models import provider_failure

        # 2.2: the generation this write lands in, and the adapter bound to
        # its connection. While a rebuild runs that is the building one, and
        # its own profile and model are the ones to embed with and guard by:
        # the KB row's describe the generation search reads.
        target, adapter = await self._target(adapter, workspace_id, kb_id)
        if target.id is not None:
            # 2.3: a generation embeds with the profile it was built for. The
            # KB row holds the settings it *should* have, which reach the
            # vectors only through a rebuild.
            embed_profile = target.embed_profile
        if target.state != ACTIVE:
            embed_model = target.embed_model
        key = target.key

        profile = (
            await self._models.resolve_profile(workspace_id, embed_profile)
            if embed_profile
            else await self._models.resolve_builtin(workspace_id, "embedding")
        )
        if profile is None:
            raise knowledge_error(
                PROFILE_MISSING,
                f"This knowledge base's embedding model “{embed_profile}” no longer exists."
                " Choose another one in its settings, then re-index."
                if embed_profile
                else "No embedding model is set up for this workspace. Add one to the"
                " Embedding collection under Models, then re-ingest.",
            )
        guard_embedding_drift(embed_model, profile)

        if report_stage is not None:
            await report_stage(STAGE_EMBEDDING)
        # P5.1: pass the registry so a registered in-process provider (D-G7) is
        # actually reachable — without it the code tier for embeddings is
        # unreachable outside `packages/ai`'s own tests.
        # C3 (ADR D2): a piece is a `ChunkPiece` or an enricher's `ChunkDraft`.
        # A draft's `embed_text` is what gets embedded (its `text` is what is
        # stored and shown), and one that arrives with an `embedding` already
        # (late chunking) is not embedded again. The drift guard above still
        # applies to both: a precomputed vector must come from the KB's model.
        to_embed = [
            i for i, piece in enumerate(pieces) if getattr(piece, "embedding", None) is None
        ]
        try:
            batch = await embed_texts(
                profile,
                [getattr(pieces[i], "embed_text", None) or pieces[i].text for i in to_embed],
                registry=self._registry,
                # W2: `embed_texts` slices a document into provider-sized
                # requests and beats once per slice. This is the stage that most
                # reliably exceeds the 90 s window on its own, so the boundary
                # report above is not enough on its own.
                heartbeat=heartbeat,
                # 4.2: the passage count Studio shows while this runs.
                progress=report_progress,
            )
        except Exception as error:
            # 1.1: a refused key, a model the account cannot use, a rate limit —
            # coded with the provider's own sentence, as a chat call's are.
            coded = provider_failure(
                error,
                profile=str(profile.get("name") or ""),
                provider=str(profile.get("provider") or ""),
            )
            if coded is None:
                raise
            raise coded from error

        vectors: list[list[float]] = [
            list(getattr(piece, "embedding", None) or []) for piece in pieces
        ]
        for index, vector in zip(to_embed, batch.vectors, strict=True):
            vectors[index] = vector
        dim = len(vectors[0]) if vectors else batch.dim

        if report_stage is not None:
            await report_stage(STAGE_INDEXING)
        if heartbeat is not None:
            heartbeat()
        # 2.4: a document deleted during embedding (its KB with it) must not
        # get its collection created again by this write.
        await self._require_document(workspace_id, document_id)
        try:
            built_metric = await ensure_index(adapter, workspace_id, key, dim, target.metric)
        except CollectionWidthError as error:
            # The store holds this KB's vectors at another width: the model
            # changed (a cleared `embed_model` let the guard above through).
            # The adapter refused to drop them, so nothing else was lost.
            raise EmbeddingDriftError(
                "This knowledge base was indexed with another embedding model"
                f" ({error.stored_dim} dimensions; this one makes {error.requested_dim})."
                " Re-index all documents to switch models. Nothing was deleted."
            ) from error
        # 1.2: a document deleted while it was being embedded is not written
        # back. Checked here, after the long stages, rather than only when the
        # row was first read: the delete may have landed at any point since.
        await self._require_document(workspace_id, document_id)
        # Replace, never append: a re-run of the same document (a reingest, a
        # workflow re-firing on the same doc_key) must leave the KB holding one
        # copy. 1.7: a store that can prune (`DocumentPrunable`) gets the new
        # chunks first and loses the old ones after, so the document stays
        # searchable throughout and a failed upsert leaves the old version; any
        # other store still deletes first.
        prunable = isinstance(adapter, DocumentPrunable)
        if not prunable:
            await adapter.delete(workspace_id, key, document_id=document_id)
        chunks = [
            Chunk(
                # 1.7: deterministic, so a retried upsert overwrites rather
                # than adds, and an unchanged chunk keeps its id.
                id=chunk_id(document_id, ordinal, piece.text),
                document_id=document_id,
                ord=ordinal,
                text=piece.text,
                embedding=vector,
                # Document facts first, so a per-piece key of the same name wins
                # — it describes *this* piece and is the more specific claim.
                # A synthetic chunk (a summary, a generated question) says so.
                metadata={
                    **doc_metadata,
                    **piece.metadata,
                    **({"is_synthetic": True} if getattr(piece, "is_synthetic", False) else {}),
                },
            )
            for ordinal, (piece, vector) in enumerate(zip(pieces, vectors, strict=True))
        ]
        await _upsert_with_heartbeat(adapter, workspace_id, key, chunks, heartbeat=heartbeat)
        if prunable:
            await adapter.delete_document_except(  # type: ignore[attr-defined]
                workspace_id, key, document_id, [chunk.id for chunk in chunks]
            )
        # And after: a delete that ran between the check above and the upsert
        # deleted vectors that did not exist yet, and these would outlive it.
        if not await self._document_exists(workspace_id, document_id):
            await adapter.delete(workspace_id, key, document_id=document_id)
            raise _document_deleted()
        if heartbeat is not None:
            heartbeat()
        await self._record_embedding(
            workspace_id, kb_id, batch, dim, target=target, built_metric=built_metric
        )
        await self.ledger_embedding(
            workspace_id, batch, node_id=ledger_node_id, run_id=run_id or None
        )
        token_count = await self._record_document(
            workspace_id, document_id, chunks, generation_id=target.id
        )
        return StoredChunks(chunk_count=len(chunks), embed_dim=dim, token_count=token_count)

    async def _target(
        self, adapter: VectorStoreAdapter, workspace_id: str, kb_id: str
    ) -> tuple[Generation, VectorStoreAdapter]:
        """The generation a write lands in, with its adapter (2.2).

        The caller's adapter is bound to the connection the KB row names,
        which is where the KB *should* live. A generation may live in another:
        the active one until a store move's rebuild swaps, or the building
        one of that rebuild. Each is written through its own connection."""
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            target = await write_generation(conn, kb_id)
            if target is None:  # not a vector-store KB; nothing records it
                return Generation(kb_id=kb_id, generation=0, state=ACTIVE, connection_id=None), (
                    adapter
                )
            named = (
                await conn.execute(
                    text("SELECT vector_store_connection_id FROM knowledge_bases WHERE id = :kb"),
                    {"kb": kb_id},
                )
            ).scalar()
            if target.connection_id is not None and target.connection_id != (
                str(named) if named is not None else None
            ):
                adapter = await resolve_kb_adapter(
                    conn,
                    self._registry,
                    workspace_id=workspace_id,
                    vector_store="",
                    connection_id=target.connection_id,
                )
        return target, adapter

    async def delete_document(
        self, adapter: VectorStoreAdapter, workspace_id: str, kb_id: str, document_id: str
    ) -> None:
        """Delete a document's chunks from every generation of its KB (2.2): a
        document can be in the active and the building one at once, and a
        delete that left either would bring it back at the swap."""
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT vector_store, vector_store_connection_id"
                        " FROM knowledge_bases WHERE id = :kb"
                    ),
                    {"kb": kb_id},
                )
            ).first()
            if row is None:
                return
            connection_id = (
                str(row.vector_store_connection_id)
                if row.vector_store_connection_id is not None
                else None
            )
            targets = await generation_targets(
                conn,
                self._registry,
                workspace_id=workspace_id,
                kb_id=kb_id,
                vector_store=str(row.vector_store or ""),
                connection_id=connection_id,
                adapter=adapter,
            )
        if not targets:
            await adapter.delete(workspace_id, kb_id, document_id=document_id)
        for target in targets:
            await target.adapter.delete(workspace_id, target.key, document_id=document_id)

    async def _document_exists(self, workspace_id: str, document_id: str) -> bool:
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            found = (
                await conn.execute(
                    text("SELECT 1 FROM kb_documents WHERE id = :doc AND workspace_id = :ws"),
                    {"doc": document_id, "ws": workspace_id},
                )
            ).first()
        return found is not None

    async def _require_document(self, workspace_id: str, document_id: str) -> None:
        if not await self._document_exists(workspace_id, document_id):
            raise _document_deleted()

    async def _record_document(
        self,
        workspace_id: str,
        document_id: str,
        chunks: list[Chunk],
        *,
        generation_id: str | None = None,
    ) -> int:
        """What Studio shows about a document, written where Studio reads it.

        Counts and metadata key *names* only (ADR D1). Studio used to count
        `kb_chunks` rows and list their metadata keys for its filter picker;
        with the chunks living only in the customer's store, this row is the one
        place both can come from without asking the store on every page view.
        The values stay in the store: a key name says what can be filtered on,
        a value would be knowledge content.
        """
        from tamtree_nodes.chunking import count_tokens

        tokens = sum(count_tokens(chunk.text) for chunk in chunks)
        keys = sorted({key for chunk in chunks for key in chunk.metadata})
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            await conn.execute(
                text(
                    "UPDATE kb_documents SET chunk_count = :chunks, token_count = :tokens,"
                    " metadata_keys = :keys, generation_id = :generation, updated_at = now()"
                    " WHERE id = :doc AND workspace_id = :ws"
                ),
                {
                    # 2.2: the generation that now holds it.
                    "generation": generation_id,
                    "chunks": len(chunks),
                    "tokens": tokens,
                    "keys": keys,
                    "doc": document_id,
                    "ws": workspace_id,
                },
            )
        return tokens

    async def _record_embedding(
        self,
        workspace_id: str,
        kb_id: str,
        batch: Any,
        dim: int,
        *,
        target: Generation | None = None,
        built_metric: str | None = None,
    ) -> None:
        """Stamp the KB with what its vectors were produced by (P3.4).

        `embed_dim` was already written by `ensure_collection`; this adds the
        model, and writes both together so they cannot disagree. Guarded by
        `embed_model = ''` so it is the *first* successful write that establishes
        the pair — a later one re-stating the same values is a no-op, and a later
        one stating different values never gets here because
        `guard_embedding_drift` refused it.

        Not best-effort, unlike the title and the stage: this is the value the
        drift guard reads, and a KB whose provenance silently failed to record is
        a KB the guard cannot protect.
        """
        model = f"{batch.provider}/{batch.model}"
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            # 2.2: the KB row is the active generation's record. A building
            # generation's vectors are not what search reads yet.
            if target is None or target.state == ACTIVE:
                await conn.execute(
                    text(
                        "UPDATE knowledge_bases SET embed_model = :model, embed_dim = :dim,"
                        " updated_at = now()"
                        " WHERE id = :kb AND workspace_id = :ws AND embed_model = ''"
                    ),
                    {"model": model, "dim": dim, "kb": kb_id, "ws": workspace_id},
                )
            if target is not None and target.id is not None:
                await conn.execute(
                    text(
                        "UPDATE kb_index_generations SET embed_model = :model, dim = :dim"
                        " WHERE id = :id AND embed_model = ''"
                    ),
                    {"model": model, "dim": dim, "id": target.id},
                )
                if built_metric is not None:
                    # The collection was built before metrics were honoured,
                    # so it has the one it has; record that, not the wish.
                    await conn.execute(
                        text("UPDATE kb_index_generations SET metric = :metric WHERE id = :id"),
                        {"metric": built_metric, "id": target.id},
                    )

    async def ledger_embedding(
        self, workspace_id: str, batch: Any, *, node_id: str, run_id: str | None
    ) -> None:
        """One `usage_ledger` row per embedding pass (P3.4; per pass since 1.7).

        `node_id` is unique per document (`kb-ingest:` for the built-in pipeline,
        `kb-upsert:` for a workflow) and `attempt` counts the passes, matched with
        `IS NOT DISTINCT FROM` on `run_id` because ingest's rows carry NULL and an
        upsert's carry the run that wrote them, and `= NULL` is never true. One
        ingest per document at a time (1.2) is what keeps two passes from taking
        the same number.

        Best-effort: the chunks are already stored and searchable by the time
        this runs, so losing a ledger row costs accounting accuracy, while
        raising here would cost the user a document they can see was indexed.
        """
        if not batch.tokens:
            return
        try:
            cost = await self._embedding_cost(batch)
            async with self._engine.begin() as conn:
                await set_tenant(conn, workspace_id)
                await conn.execute(
                    text(
                        # 1.7: one row per embedding pass, numbered by
                        # `attempt`. Every pass called the provider and was
                        # billed for it — a re-ingest, a re-index, a retry — so
                        # the old "first row wins" left all but the first ingest
                        # of every document off the ledger.
                        "INSERT INTO usage_ledger (workspace_id, run_id, node_id, attempt,"
                        " provider, model, tokens_in, tokens_out, cost_usd)"
                        " SELECT :ws, :run_id, :node_id, COALESCE(MAX(attempt), 0) + 1,"
                        " :provider, :model, :tokens, 0, :cost FROM usage_ledger"
                        " WHERE run_id IS NOT DISTINCT FROM :run_id AND node_id = :node_id"
                        " AND workspace_id = :ws"
                    ),
                    {
                        "ws": workspace_id,
                        "run_id": run_id,
                        "node_id": node_id,
                        "provider": batch.provider,
                        "model": batch.model,
                        # Embedding is input-only: there are no output tokens to
                        # bill, and writing 0 says that rather than leaving a
                        # reader to wonder whether they went unrecorded.
                        "tokens": batch.tokens,
                        "cost": cost,
                    },
                )
        except Exception:
            logger.warning("could not ledger embedding spend for %s", node_id, exc_info=True)
            record_soft_failure("money.embedding_spend")  # R8

    async def _embedding_cost(self, batch: Any) -> Decimal:
        """Priced through the same `step_cost_usd` every other ledger row uses,
        so knowledge spend is comparable with run spend rather than merely
        present. An unpriced model ledgers zero cost with its token count intact
        — the tokens are the fact, the price is a lookup that may legitimately be
        missing for a local or self-hosted embedder."""
        from tamtree_ai.pricing import step_cost_usd

        rates = await self._models.resolve_pricing(batch.provider, batch.model)
        if rates is None:
            return Decimal(0)
        return step_cost_usd(
            batch.tokens,
            0,
            input_per_1k=rates["input_per_1k"],
            output_per_1k=rates["output_per_1k"],
        )


@dataclass(frozen=True)
class _KbConfig:
    """Everything a write needs from the knowledge base row — read once per
    call, because the alternative is re-reading it per document and letting the
    KB's config change halfway through one node's batch."""

    embed_profile: str
    embed_model: str
    chunk_strategy: str
    chunk_target_tokens: int
    chunk_overlap_pct: int
    prep: dict[str, Any]
    vector_store: str
    connection_id: str | None
    #: ADR D1: `None` for an unbound KB, which refuses writes.
    backing: str | None = "vector_store"


class KnowledgeIndexService:
    """Write items into a knowledge base from inside a run (P9.1, D-K11).

    The unit is a **document**, keyed by `doc_key`: items sharing one are one
    document, and re-running with the same key replaces that document's chunks
    rather than adding a second copy. That is what makes a pipeline safe to run
    on a schedule, and it is the reason `doc_key` defaults to a hash of the text
    instead of to nothing — a node whose author never thought about idempotency
    still gets it.

    What it does *not* do is choose anything the knowledge base already decides.
    Chunking, the embedding profile, the vector store and redaction all come off
    the KB row, so a document written here is indistinguishable from one the
    upload path produced — the same chunks, the same vectors, the same filters.
    """

    def __init__(
        self, *, engine: AsyncEngine, registry: PluginRegistry, models: ModelResolver
    ) -> None:
        self._engine = engine
        self._registry = registry
        self._models = models
        self._writer = ChunkWriter(engine=engine, registry=registry, models=models)

    async def upsert(
        self,
        workspace_id: str,
        kb_id: str,
        items: Sequence[IndexItem],
        *,
        run_id: str = "",
        workflow_id: str = "",
        node_id: str = "",
    ) -> IndexResult:
        from tamtree_nodes.prep import prep_config_from

        if not items:
            return IndexResult(documents=0, chunks=0, items=[])

        config = await self._kb_config(workspace_id, kb_id)
        adapter = await self._adapter(workspace_id, kb_id, config)
        # P7.3's block, read off the KB. A workflow-written document has no
        # source of its own to override it, which is the point: `redact` is
        # knowledge-base-level protection, and a pipeline feeding the KB must not
        # be the way around it.
        prep = prep_config_from(config.prep)
        redactor = resolve_redactor(self._registry, prep, workspace_id)

        grouped: dict[str, list[IndexItem]] = {}
        order: list[str] = []
        keys: list[str] = []
        for item in items:
            key = item.doc_key.strip() or _derive_doc_key(item.text)
            keys.append(key)
            if key not in grouped:
                grouped[key] = []
                order.append(key)
            grouped[key].append(item)

        written: dict[str, IndexedItem] = {}
        for key in order:
            written[key] = await self._write_document(
                workspace_id=workspace_id,
                kb_id=kb_id,
                adapter=adapter,
                config=config,
                prep=prep,
                redactor=redactor,
                doc_key=key,
                items=grouped[key],
                run_id=run_id,
                workflow_id=workflow_id,
                node_id=node_id,
            )

        if redactor is not None and redactor.counts:
            await self._record_redaction_event(
                workspace_id, redactor, run_id=run_id, node_id=node_id
            )
        return IndexResult(
            documents=len(order),
            chunks=sum(entry.chunk_count for entry in written.values()),
            items=[written[key] for key in keys],
        )

    async def _write_document(
        self,
        *,
        workspace_id: str,
        kb_id: str,
        adapter: VectorStoreAdapter,
        config: _KbConfig,
        prep: "PrepConfig",
        redactor: "Redactor | None",
        doc_key: str,
        items: list[IndexItem],
        run_id: str,
        workflow_id: str,
        node_id: str,
    ) -> IndexedItem:
        title = _first_title(items)
        source_config = {
            "doc_key": doc_key,
            "run_id": run_id,
            "workflow_id": workflow_id,
            "node_id": node_id,
        }
        document_id, stored_hash, stored_fingerprint, stored_chunks = await self._claim_document(
            workspace_id, kb_id, doc_key=doc_key, title=title, source_config=source_config
        )

        content_hash = _content_hash(items)
        fingerprint = _config_fingerprint(config, prep)
        # A stored hash of `''` means "nothing recorded" and never matches, so a
        # document written before this column existed takes the full path once.
        if stored_hash and (stored_hash, stored_fingerprint) == (content_hash, fingerprint):
            await self._finish_document(
                workspace_id, document_id, chunk_count=stored_chunks, error=""
            )
            return IndexedItem(
                doc_key=doc_key,
                document_id=document_id,
                chunk_count=stored_chunks,
                skipped=True,
            )

        try:
            pieces = await self._pieces(items, config=config, redactor=redactor)
            metadata = {"source_kind": WORKFLOW_SOURCE_KIND, "doc_key": doc_key}
            if title:
                metadata["title"] = title
            if not pieces:
                # An item that redacted or trimmed down to nothing is still a
                # real answer: the document exists and holds no chunks. Recorded
                # rather than left half-written, so the next run skips it.
                await self._writer.delete_document(adapter, workspace_id, kb_id, document_id)
                chunk_count = 0
            else:
                result = await self._writer.write(
                    adapter=adapter,
                    workspace_id=workspace_id,
                    kb_id=kb_id,
                    document_id=document_id,
                    pieces=pieces,
                    doc_metadata=metadata,
                    embed_profile=config.embed_profile,
                    embed_model=config.embed_model,
                    ledger_node_id=f"kb-upsert:{document_id}",
                    run_id=run_id,
                )
                chunk_count = result.chunk_count
        except Exception as error:
            # The document row exists and says `ingesting`; leaving it there
            # would be a permanent lie. The step still fails — an upsert that
            # reported success while storing nothing is the failure this whole
            # seam exists to make impossible.
            await self._finish_document(
                workspace_id, document_id, chunk_count=None, error=str(error), status="error"
            )
            raise

        await self._finish_document(workspace_id, document_id, chunk_count=chunk_count, error="")
        await self._record_sync_state(workspace_id, document_id, content_hash, fingerprint)
        return IndexedItem(doc_key=doc_key, document_id=document_id, chunk_count=chunk_count)

    async def _pieces(
        self,
        items: list[IndexItem],
        *,
        config: _KbConfig,
        redactor: "Redactor | None",
    ) -> "list[ChunkPiece]":
        """The items of one document, as the chunks that will be embedded.

        Two paths, chosen per item rather than per document, because a pipeline
        may legitimately mix them: an item marked `is_chunk` was split upstream
        (by `knowledge_chunk`, or by the author's own Code node) and is stored as
        it stands, while plain text goes through the KB's own strategy — the same
        `chunk_document` the upload path calls, so the two produce identical
        chunks from identical text.

        **Redaction happens here, before chunking** (D-K16), for the reason the
        ingest path redacts blocks rather than chunks: a value that straddles a
        boundary must not survive by being split in half. Metadata values are
        redacted too — a workflow can put an email address in an attribute as
        easily as in the text.
        """
        from tamtree_nodes.chunking import Block, ChunkPiece, chunk_document
        from tamtree_nodes.prep import redact_metadata

        pieces: list[ChunkPiece] = []
        for item in items:
            body = item.text
            metadata = dict(item.metadata)
            if redactor is not None:
                body = await redactor(body)
                metadata = await redact_metadata(metadata, redactor)
            if not body.strip():
                continue
            if item.is_chunk:
                pieces.append(ChunkPiece(text=body, metadata=metadata))
                continue
            for piece in chunk_document(
                [Block(text=body)],
                strategy=config.chunk_strategy,
                target_tokens=config.chunk_target_tokens,
                overlap_pct=config.chunk_overlap_pct,
            ):
                pieces.append(
                    # The item's metadata first: a chunker-derived key
                    # (`headings_path`) describes this piece and is the more
                    # specific claim, exactly as on the ingest path.
                    ChunkPiece(text=piece.text, metadata={**metadata, **piece.metadata})
                )
        return pieces

    async def _kb_config(self, workspace_id: str, kb_id: str) -> _KbConfig:
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT embed_profile, embed_model, chunk_strategy,"
                        " chunk_target_tokens, chunk_overlap_pct, prep,"
                        " vector_store, vector_store_connection_id, backing, status, mode,"
                        " attached->>'collection' AS collection"
                        " FROM knowledge_bases WHERE id = :kb AND workspace_id = :ws"
                    ),
                    {"kb": kb_id, "ws": workspace_id},
                )
            ).first()
        if row is None:
            # Same message for "gone" and "another workspace's" — telling them
            # apart would confirm the second one exists (BC3).
            raise KnowledgeBaseNotFoundError(f"knowledge base {kb_id!r} not found")
        # H2: a workflow's index step is a use, and nothing uses a draft.
        if row.status == "draft":
            raise KnowledgeBaseDraftError(
                "this knowledge base is a draft; finish setting it up before writing to it"
            )
        # ADR D3: nothing writes to a collection Tamtree did not make.
        if row.mode == "attached":
            raise KnowledgeBaseReadOnlyError(
                f"this knowledge base reads the existing collection {row.collection!r}"
                " and never writes to it; index into a knowledge base Tamtree manages"
            )
        return _KbConfig(
            embed_profile=str(row.embed_profile or ""),
            embed_model=str(row.embed_model or ""),
            chunk_strategy=str(row.chunk_strategy or "auto"),
            chunk_target_tokens=int(row.chunk_target_tokens),
            chunk_overlap_pct=int(row.chunk_overlap_pct),
            prep=_as_dict(row.prep),
            vector_store=str(row.vector_store or ""),
            connection_id=(
                str(row.vector_store_connection_id)
                if row.vector_store_connection_id is not None
                else None
            ),
            backing=row.backing,
        )

    async def _adapter(
        self, workspace_id: str, kb_id: str, config: _KbConfig
    ) -> VectorStoreAdapter:
        """The KB's store, through P8.1's one resolver — connection, then the
        `vector_store` name, then built-in. Called rather than re-derived so a
        BYOVS knowledge base is written to the same place the search reads.

        Refuses a KB that is unbound or provider-backed (ADR D1): an unbound KB
        has nowhere to write, and a provider KB is written by its provider.
        """
        if config.backing is None:
            raise KnowledgeBaseUnboundError(
                "choose where this knowledge lives before writing to it"
            )
        if config.backing != "vector_store":
            raise RuntimeError(
                "this knowledge base is backed by a provider, which owns its own"
                " ingestion; workflows cannot write chunks into it"
            )
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            return await resolve_kb_adapter(
                conn,
                self._registry,
                workspace_id=workspace_id,
                vector_store=config.vector_store,
                connection_id=config.connection_id,
            )

    async def _claim_document(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        doc_key: str,
        title: str,
        source_config: dict[str, Any],
    ) -> tuple[str, str, str, int]:
        """Find or create this doc_key's document, and mark it in flight.

        `ON CONFLICT` on 0081's partial unique index rather than a read followed
        by a write: two runs of the same workflow can overlap, and a read-then-
        insert would give one doc_key two documents — which is precisely the
        duplicate the key exists to prevent, arriving only under concurrency and
        therefore only in production.

        Returns the stored hash, fingerprint and chunk count from *before* the
        update, which the caller needs to decide whether anything has to be
        re-embedded. They survive the `DO UPDATE` because it never touches them.
        """
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "INSERT INTO kb_documents"
                        " (id, workspace_id, kb_id, source_kind, source_config, uri,"
                        "  mime_type, title, status)"
                        " VALUES (:id, :ws, :kb, :kind, CAST(:config AS jsonb), :uri,"
                        "  'text/plain', :title, 'ingesting')"
                        " ON CONFLICT (workspace_id, kb_id, (source_config->>'doc_key'))"
                        " WHERE source_kind = 'workflow' DO UPDATE"
                        " SET source_config = EXCLUDED.source_config,"
                        "     title = EXCLUDED.title,"
                        "     status = 'ingesting', error = '', updated_at = now()"
                        " RETURNING id, content_hash, config_fingerprint, chunk_count"
                    ),
                    {
                        "id": str(uuid7()),
                        "ws": workspace_id,
                        "kb": kb_id,
                        "kind": WORKFLOW_SOURCE_KIND,
                        "config": json.dumps(source_config),
                        # The key doubles as the uri: it is what a person reading
                        # the documents table has to recognise the row by, and a
                        # workflow-written document has no URL to show instead.
                        "uri": doc_key,
                        "title": title[:_MAX_TITLE_LEN],
                    },
                )
            ).one()
        return (
            str(row.id),
            str(row.content_hash or ""),
            str(row.config_fingerprint or ""),
            int(row.chunk_count or 0),
        )

    async def _finish_document(
        self,
        workspace_id: str,
        document_id: str,
        *,
        chunk_count: int | None,
        error: str,
        status: str = "ready",
    ) -> None:
        assignments = "status = :status, error = :error, updated_at = now()"
        params: dict[str, Any] = {
            "status": status,
            "error": error[:_MAX_ERROR_LEN],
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

    async def _record_sync_state(
        self, workspace_id: str, document_id: str, content_hash: str, fingerprint: str
    ) -> None:
        """What was written and under what config, so the next run can skip it.

        Written last and only on the path where chunks actually landed:
        recording a hash for a write that failed after this point would let the
        next run skip a document whose vectors were never stored.
        """
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            await conn.execute(
                text(
                    "UPDATE kb_documents SET content_hash = :hash,"
                    " config_fingerprint = :fingerprint, updated_at = now()"
                    " WHERE id = :doc AND workspace_id = :ws"
                ),
                {
                    "hash": content_hash,
                    "fingerprint": fingerprint,
                    "doc": document_id,
                    "ws": workspace_id,
                },
            )

    async def _record_redaction_event(
        self, workspace_id: str, redactor: "Redactor", *, run_id: str, node_id: str
    ) -> None:
        """One **attributed** `guardrail_events` row per redacting upsert (D-K16).

        The counterpart to the built-in ingest's unattributed one, and the
        difference is the whole reason P9.1 was worth wiring to the same gateway:
        this runs *inside* a run, so `run_id` is set, the decision lands on the
        run's trace like any middleware verdict, and `runs.trust_status` rolls to
        the `redacted` rung for free — no extra code, because the rollup already
        watches this table.

        The detail is counts and kinds, never values — a log that quotes the
        secret it removed has not removed it.

        Best-effort: the chunks are stored and the text is already redacted by
        the time this runs, so losing the row costs an audit entry rather than
        the protection it records.
        """
        from tamtree_kernel.guardrails import GuardrailEventRecord

        from tamtree_server.guardrail_gateway import PgGuardrailGateway

        try:
            await PgGuardrailGateway(self._engine).record_event(
                GuardrailEventRecord(
                    workspace_id=workspace_id,
                    run_id=run_id or None,
                    step_id=node_id or "kb-upsert",
                    detector="pii",
                    direction="in",
                    tier="inline",
                    action="redact",
                    detail=f"redacted {redactor.total} span(s): {redactor.summary()}",
                )
            )
        except Exception:
            logger.warning("could not record the redaction event for run %s", run_id, exc_info=True)


class EngineIndexer:
    """Adapts `KnowledgeIndexService` to the SDK's `Indexer` seam (P9.1).

    Thin for the reasons `EngineRetriever` is thin: the engine and the nodes
    never see server types, and `KnowledgeBaseNotFoundError` becomes a plain
    `LookupError` — a node cannot import the server (§20.2), so it cannot catch
    the specific type, but it can catch the base class the error already
    subclasses. Re-raising as that base makes the contract explicit rather than
    leaving the node depending on an inheritance detail.
    """

    def __init__(self, service: KnowledgeIndexService) -> None:
        self._service = service

    async def upsert(
        self,
        workspace_id: str,
        kb_id: str,
        items: list[IndexItem],
        *,
        run_id: str = "",
        workflow_id: str = "",
        node_id: str = "",
    ) -> IndexResult:
        try:
            return await self._service.upsert(
                workspace_id,
                kb_id,
                items,
                run_id=run_id,
                workflow_id=workflow_id,
                node_id=node_id,
            )
        except KnowledgeBaseNotFoundError as error:
            raise LookupError(str(error)) from error


def _derive_doc_key(text_in: str) -> str:
    """The default `doc_key`: a hash of the text itself.

    Chosen over "a new document every time" because an author who never named a
    key still gets idempotency — a pipeline re-run over an unchanged corpus
    updates the same rows instead of doubling the knowledge base. The cost is
    that *edited* text becomes a new document and the old one lingers, which is
    exactly why the node's description tells authors to supply a stable key when
    they have one.
    """
    return hashlib.sha256(text_in.encode()).hexdigest()[:_DERIVED_KEY_LEN]


def _content_hash(items: Sequence[IndexItem]) -> str:
    """sha256 over what this upsert is asking to store.

    Metadata is folded in beside the text because P3.3 copies it onto every
    chunk: a workflow that changes only an attribute has changed the chunks, and
    a hash that ignored it would skip the very re-index the change needs. The
    `is_chunk` flag joins it for the same reason — the same text pre-split and
    not pre-split produce different chunks.
    """
    digest = hashlib.sha256()
    for item in items:
        payload = json.dumps(
            {"text": item.text, "metadata": item.metadata, "is_chunk": item.is_chunk},
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        digest.update(f"{len(payload)}\0".encode())
        digest.update(payload.encode())
    return digest.hexdigest()


def _config_fingerprint(config: _KbConfig, prep: "PrepConfig") -> str:
    """sha256 over the settings that decide what the items become.

    The same rule the ingest path follows, and the same reason: equal content
    plus an equal fingerprint is what licenses the skip, so anything that would
    change a stored chunk has to be in here. `prep` joins it only when something
    is configured, so a KB that prepares nothing hashes as it did before P7.3.
    """
    payload = json.dumps(
        {
            "embed_profile": config.embed_profile,
            "chunk_strategy": config.chunk_strategy,
            "chunk_target_tokens": config.chunk_target_tokens,
            "chunk_overlap_pct": config.chunk_overlap_pct,
            **({"prep": prep.fingerprint_payload()} if not prep.is_noop else {}),
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _first_title(items: Sequence[IndexItem]) -> str:
    """The document's title, from the first item that offers one.

    First rather than last, and never synthesized from the text: an author who
    titles one item of a document has named the document, and guessing a title
    from a chunk of prose produces something worse than an empty cell.
    """
    for item in items:
        title = str(item.metadata.get("title") or "").strip()
        if title:
            return title
    return ""


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    return {}
