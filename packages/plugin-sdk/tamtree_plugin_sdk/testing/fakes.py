"""Fakes for contract tests. Full ``NodeTestKit`` is in ``node_test_kit``."""

import dataclasses
import hashlib
import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, NoReturn

import httpx

from tamtree_plugin_sdk.assets import AssetInfo, AssetSource, detect_kind
from tamtree_plugin_sdk.credential_setup import SetupContext
from tamtree_plugin_sdk.extensions import SourceDocument
from tamtree_plugin_sdk.functions import (
    AwsCredentials,
    EnvelopeBinary,
    EnvelopeS3Location,
    FunctionProvider,
    IdentityUnavailable,
)
from tamtree_plugin_sdk.http_client import SafeHttpClient
from tamtree_plugin_sdk.indexing import IndexedItem, IndexItem, IndexResult
from tamtree_plugin_sdk.items import BinaryRef, Item
from tamtree_plugin_sdk.records import RecordSource
from tamtree_plugin_sdk.retrieval import RetrievalPayload, RetrievalUsed, RetrievedChunk
from tamtree_plugin_sdk.suspension import CallbackWait, PollWait, ResumeHandle, raise_suspended
from tamtree_plugin_sdk.toolbox import ToolboxResult
from tamtree_plugin_sdk.tools import ToolLimits, ToolResult, ToolRuntime, ToolSpec

if TYPE_CHECKING:
    # A type-only import: `node_test_kit` imports this module.
    from tamtree_plugin_sdk.testing.node_test_kit import RecordingTransport


class FakeAssetStore:
    """In-memory `AssetStore` for exercising the asset nodes. Shares
    the owning context's binary dict so a `save` then a later `get_binary`
    (via a `Load Asset` `BinaryRef`) resolves the same bytes; content-hash
    dedupe and name/kind/tag filters mirror the real store."""

    def __init__(self, *, workspace_id: str, run_id: str, binaries: dict[str, bytes]) -> None:
        self._workspace_id = workspace_id
        self._run_id = run_id
        self._binaries = binaries
        self._assets: list[AssetInfo] = []

    def _seed(self, info: AssetInfo, data: bytes) -> None:
        self._binaries[info.content_storage_key] = data
        self._assets.append(info)

    async def save(
        self,
        *,
        data: bytes | BinaryRef,
        name: str,
        mime_type: str,
        kind: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AssetInfo:
        raw = self._binaries[data.storage_key] if isinstance(data, BinaryRef) else data
        content_hash = hashlib.sha256(raw).hexdigest()
        new_tags = list(metadata.get("tags", [])) if metadata else []
        for index, existing in enumerate(self._assets):
            if existing.content_hash == content_hash:
                # Set-union new tags into the existing row (name/kind immutable),
                # mirroring the real store's dedupe tag-merge.
                current = list(existing.metadata.get("tags", []))
                merged = current + [t for t in new_tags if t not in current]
                if merged != current:
                    meta = {**existing.metadata, "tags": merged}
                    existing = dataclasses.replace(existing, metadata=meta)
                    self._assets[index] = existing
                return dataclasses.replace(existing, deduped=True)
        asset_id = f"asset_{len(self._assets)}"
        now = datetime.now(UTC)
        info = AssetInfo(
            id=asset_id,
            workspace_id=self._workspace_id,
            name=name,
            kind=kind or detect_kind(mime_type),
            mime_type=mime_type,
            size_bytes=len(raw),
            storage_key=f"ws/{self._workspace_id}/assets/{asset_id}",
            content_hash=content_hash,
            created_by_run_id=self._run_id,
            created_at=now,
            updated_at=now,
            metadata=dict(metadata or {}),
        )
        self._seed(info, raw)
        return info

    async def resolve(
        self, *, asset_id: str | None = None, name: str | None = None
    ) -> AssetInfo | None:
        if asset_id:
            return next((a for a in self._assets if a.id == asset_id), None)
        if name:
            matches = [a for a in self._assets if a.name == name]
            return matches[-1] if matches else None
        return None

    async def list(
        self,
        *,
        kind: str | None = None,
        source: AssetSource | None = None,
        tags: Sequence[str] | None = None,
        name_query: str | None = None,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AssetInfo]:
        results = list(reversed(self._assets))  # newest first
        if kind:
            results = [a for a in results if a.kind == kind]
        if source:
            results = [a for a in results if a.source == source]
        if tags:
            wanted = set(tags)
            results = [a for a in results if wanted <= set(a.metadata.get("tags", []))]
        if name_query:
            results = [a for a in results if name_query.lower() in a.name.lower()]
        if created_after:  # Honor the date window (was silently ignored)
            results = [a for a in results if a.created_at >= created_after]
        if created_before:
            results = [a for a in results if a.created_at <= created_before]
        return results[offset : offset + limit]


class FakeBinaryPutter:
    """In-memory `BinaryPutter` for exercising `ToolRuntime`s
    in tests — mints refs the same way `FakeExecutionContext.put_binary`
    does, against a shared `binaries` dict so a tool's binary output is
    later reachable via a `FakeExecutionContext.get_binary` on the same
    dict (mirrors `FakeAssetStore`'s shared-dict pattern)."""

    def __init__(self, *, workspace_id: str, binaries: dict[str, bytes]) -> None:
        self._workspace_id = workspace_id
        self._binaries = binaries

    async def put_binary(
        self, data: bytes, mime_type: str, file_name: str | None = None
    ) -> BinaryRef:
        binary_id = f"bin_{len(self._binaries)}"
        ref = BinaryRef(
            id=binary_id,
            file_name=file_name,
            mime_type=mime_type,
            size_bytes=len(data),
            storage_key=f"ws/{self._workspace_id}/binary/{binary_id}",
        )
        self._binaries[ref.storage_key] = data
        return ref


class FakeBinaryStore(FakeBinaryPutter):
    """In-memory bidirectional `BinaryStore` — `FakeBinaryPutter`
    plus `get_binary`, for exercising runtimes that materialize input binaries
    (the Code node's `materialize_binaries` path). Reads back from the same
    shared `binaries` dict its `put_binary` writes to."""

    async def get_binary(self, ref: BinaryRef) -> bytes:
        try:
            return self._binaries[ref.storage_key]
        except KeyError:
            raise FileNotFoundError(ref.storage_key) from None


class FakeRetriever:
    """In-memory `Retriever` for exercising the knowledge nodes.

    Seeded per (workspace, kb) with plain chunk texts, and "retrieves" by naive
    term overlap. That is deliberately not a search: the point is to exercise the
    *node* — parameter passthrough, output shaping, error surface — while ranking
    quality is proved against real stores in the conformance and
    retrieval-quality suites, where it belongs.

    Two behaviours the node genuinely depends on are faithful: an unknown
    (workspace, kb) raises `LookupError`, mirroring the service's not-found for a
    foreign `kb_id`, and every call is recorded on `.calls` so a test can assert
    what the node *asked for* rather than only what it got back.
    """

    def __init__(self, *, corpus: dict[tuple[str, str], list[str]] | None = None) -> None:
        self._corpus = dict(corpus or {})
        self.calls: list[dict[str, Any]] = []

    def seed(self, workspace_id: str, kb_id: str, texts: Sequence[str]) -> None:
        self._corpus[(workspace_id, kb_id)] = list(texts)

    async def search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        *,
        kb_ids: list[str] | None = None,
        k: int | None = None,
        mode: str | None = None,
        alpha: float | None = None,
        filters: dict[str, Any] | None = None,
        threshold: float | None = None,
        neighbor_radius: int | None = None,
        rerank: bool | None = None,
        explain: bool = False,
        max_rounds: int | None = None,
    ) -> RetrievalPayload:
        self.calls.append(
            {
                "workspace_id": workspace_id,
                "kb_id": kb_id,
                "query": query,
                "k": k,
                "mode": mode,
                "alpha": alpha,
                "filters": filters,
                "threshold": threshold,
                "neighbor_radius": neighbor_radius,
                # Recorded, not honoured: this fake ranks by term overlap, and a
                # second pass over its own ordering would be theatre. A test
                # asserting the node *asked* for one reads `.calls`; one
                # asserting a reranker's behaviour belongs in `packages/ai`.
                "rerank": rerank,
                "explain": explain,
                # 2.14.0: only when the node asked for several bases, so a
                # one-base call records exactly what it always did.
                **({"kb_ids": list(kb_ids)} if kb_ids else {}),
                # Recorded, not honoured: one round of term overlap is all this
                # fake does.
                **({"max_rounds": max_rounds} if max_rounds else {}),
            }
        )
        if kb_ids:
            # Federated: each base searched alone, merged by score — a stand-in
            # for fusion, not a model of it. Each chunk names its base.
            payloads = [
                await self._search_one(
                    workspace_id,
                    base,
                    query,
                    k=k,
                    threshold=threshold,
                    neighbor_radius=neighbor_radius,
                    explain=explain,
                )
                for base in kb_ids
            ]
            merged = sorted(
                (
                    dataclasses.replace(chunk, kb_id=base)
                    for base, payload in zip(kb_ids, payloads, strict=True)
                    for chunk in payload.chunks
                    if not chunk.is_context
                ),
                key=lambda chunk: -chunk.score,
            )[: k if k is not None else 5]
            first = payloads[0].used
            return RetrievalPayload(
                chunks=merged,
                chunk_ids=[chunk.id for chunk in merged],
                used=dataclasses.replace(first, kb_ids=list(kb_ids)),
            )
        return await self._search_one(
            workspace_id,
            kb_id,
            query,
            k=k,
            mode=mode,
            alpha=alpha,
            threshold=threshold,
            neighbor_radius=neighbor_radius,
            explain=explain,
        )

    async def _search_one(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        *,
        k: int | None = None,
        mode: str | None = None,
        alpha: float | None = None,
        threshold: float | None = None,
        neighbor_radius: int | None = None,
        explain: bool = False,
    ) -> RetrievalPayload:
        if (workspace_id, kb_id) not in self._corpus:
            raise LookupError(f"knowledge base {kb_id!r} not found")

        terms = {term for term in query.lower().split() if term}
        scored: list[tuple[float, int, str]] = []
        for ordinal, text in enumerate(self._corpus[(workspace_id, kb_id)]):
            overlap = len(terms & set(text.lower().split()))
            if overlap:
                scored.append((overlap / max(len(terms), 1), ordinal, text))
        # Best overlap first, ties on seeded order so results are stable.
        scored.sort(key=lambda row: (-row[0], row[1]))
        if threshold is not None:
            scored = [row for row in scored if row[0] >= threshold]
        limit = k if k is not None else 5
        chunks: list[RetrievedChunk] = [
            RetrievedChunk(
                id=f"{kb_id}-c{ordinal}",
                document_id=f"{kb_id}-doc",
                document_title="seeded.txt",
                ord=ordinal,
                text=text,
                score=score,
                metadata={},
                dense_rank=(index + 1) if explain else None,
                keyword_rank=(index + 1) if explain else None,
            )
            for index, (score, ordinal, text) in enumerate(scored[:limit])
        ]
        # Neighbours by seeded position, deduped against the hits and
        # each other, each appended after the hit that pulled it in — the
        # same contract the real service implements, so a node test can
        # exercise `is_context` without a database.
        radius = 0 if neighbor_radius is None else max(0, min(int(neighbor_radius), 2))
        if radius:
            corpus = self._corpus[(workspace_id, kb_id)]
            seen = {chunk.ord for chunk in chunks}
            expanded: list[RetrievedChunk] = []
            for hit in chunks:
                expanded.append(hit)
                for ordinal in range(hit.ord - radius, hit.ord + radius + 1):
                    if ordinal in seen or not 0 <= ordinal < len(corpus):
                        continue
                    seen.add(ordinal)
                    expanded.append(
                        RetrievedChunk(
                            id=f"{kb_id}-c{ordinal}",
                            document_id=f"{kb_id}-doc",
                            document_title="seeded.txt",
                            ord=ordinal,
                            text=corpus[ordinal],
                            score=0.0,
                            metadata={},
                            is_context=True,
                        )
                    )
            chunks = expanded
        return RetrievalPayload(
            chunks=chunks,
            chunk_ids=[chunk.id for chunk in chunks],
            used=RetrievalUsed(
                mode=mode or "hybrid",
                k=limit,
                alpha=alpha,
                distance_metric="cosine",
                embed_profile="fake",
                vector_store="fake",
                neighbor_radius=radius,
            ),
        )


class FakeIndexer:
    """In-memory `Indexer` for exercising the knowledge write nodes.

    Keeps one bucket of chunk texts per (workspace, kb, doc_key) and *replaces*
    it on every upsert, which is the one behaviour the node genuinely depends
    on: `doc_key` idempotency is what makes a re-run of an unchanged pipeline
    leave the knowledge base as it was, and a fake that appended would let a
    node ship the bug it exists to prevent.

    Deliberately faithful in three more places and nowhere else. An unknown
    (workspace, kb) raises `LookupError`, mirroring the service's not-found for
    a foreign `kb_id`. Items carrying `is_chunk` are stored as they stand while
    plain text is "chunked" by paragraph — enough to tell the two paths apart
    without importing the real chunker. And every call is recorded on `.calls`,
    so a test can assert what the node *asked for*. Everything else — embedding,
    the drift guard, prep, the ledger — belongs to the service and is tested
    against a real database, not mimicked here.
    """

    def __init__(self, *, knowledge_bases: Sequence[tuple[str, str]] | None = None) -> None:
        #: (workspace, kb) pairs this indexer will accept. Explicit rather than
        #: create-on-write, so a test that mistypes a kb_id sees the same
        #: `LookupError` a deleted knowledge base produces.
        self.knowledge_bases = {tuple(pair) for pair in (knowledge_bases or [])}
        #: (workspace, kb, doc_key) -> the chunk texts currently stored.
        self.documents: dict[tuple[str, str, str], list[str]] = {}
        self.calls: list[dict[str, Any]] = []

    def seed(self, workspace_id: str, kb_id: str) -> None:
        self.knowledge_bases.add((workspace_id, kb_id))

    def chunks(self, workspace_id: str, kb_id: str, doc_key: str) -> list[str]:
        return list(self.documents.get((workspace_id, kb_id, doc_key), []))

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
        self.calls.append(
            {
                "workspace_id": workspace_id,
                "kb_id": kb_id,
                "items": list(items),
                "run_id": run_id,
                "workflow_id": workflow_id,
                "node_id": node_id,
            }
        )
        if (workspace_id, kb_id) not in self.knowledge_bases:
            raise LookupError(f"knowledge base {kb_id!r} not found")

        # Grouped by key in first-appearance order, exactly as the service does:
        # two items sharing a key are one document, so the second must extend
        # the first rather than replace what it just wrote.
        grouped: dict[str, list[IndexItem]] = {}
        keys: list[str] = []
        for item in items:
            key = item.doc_key or hashlib.sha256(item.text.encode()).hexdigest()[:32]
            if key not in grouped:
                grouped[key] = []
                keys.append(key)
            grouped[key].append(item)

        stored: dict[str, int] = {}
        for key in keys:
            texts: list[str] = []
            for item in grouped[key]:
                if item.is_chunk:
                    texts.append(item.text)
                else:
                    texts.extend(part for part in item.text.split("\n\n") if part.strip())
            self.documents[(workspace_id, kb_id, key)] = texts
            stored[key] = len(texts)

        results = [
            IndexedItem(
                doc_key=key,
                document_id=f"{kb_id}-{key}",
                chunk_count=stored[key],
            )
            for key in (
                item.doc_key or hashlib.sha256(item.text.encode()).hexdigest()[:32]
                for item in items
            )
        ]
        return IndexResult(documents=len(keys), chunks=sum(stored.values()), items=results)


class FakeExecutionContext:
    """In-memory `ExecutionContext` for exercising nodes in tests."""

    def __init__(
        self,
        *,
        run_id: str = "run_test",
        node_id: str = "node_test",
        workspace_id: str = "ws_test",
        inputs: dict[str, list[Item]] | None = None,
        params: dict[str, Any] | None = None,
        credentials: dict[str, dict[str, str]] | None = None,
        refreshed_credentials: dict[str, dict[str, str]] | None = None,
        model_profiles: dict[str, dict[str, Any]] | None = None,
        model_collections: dict[str, list[str]] | None = None,
        agents: dict[str, dict[str, Any]] | None = None,
        skills: dict[str, dict[str, Any]] | None = None,
        tool_runtime: ToolRuntime | None = None,
        egress_block_private: bool = False,
        egress_allowlist: list[str] | None = None,
        retriever: "FakeRetriever | None" = None,
        indexer: "FakeIndexer | None" = None,
        variables: dict[str, Any] | None = None,
        chunks: dict[str, list[dict[str, Any]]] | None = None,
        detectors: dict[str, dict[str, Any]] | None = None,
        function_providers: dict[str, FunctionProvider] | None = None,
        record_sources: dict[str, RecordSource] | None = None,
        toolbox_results: dict[str, ToolboxResult] | None = None,
        run_url: str | None = None,
        run_mode: Literal["live", "test"] = "live",
        state: dict[str, Any] | None = None,
        dry_run: bool = False,
    ) -> None:
        self.run_id = run_id
        self.node_id = node_id
        self.workspace_id = workspace_id
        self.logger = logging.getLogger("tamtree.testing")
        self.usage: list[dict[str, Any]] = []
        # (F): what `report_logs` collected, in call order — a node test
        # asserts on this the way it asserts on `usage`. `None` until a node
        # reports, mirroring the engine's own context: a node that reported an
        # empty capture and one that never reported are different facts on the
        # step row, and a fake that started at `[]` would let a test asserting
        # the first pass without the call ever happening.
        self.logs: list[str] | None = None
        # 2.9.0: what `report_sent` was handed, unredacted (the redaction is
        # the engine's), and whether the step was asked to dry-run.
        self.sent: dict[str, Any] | None = None
        self._dry_run = dry_run
        # 2.8.0: what `report_findings` collected, `None` until a node reports.
        self.findings: list[dict[str, Any]] | None = None
        # `$vars`: the dispatch snapshot, and the buffer a node writes into.
        self.variable_updates: dict[str, Any] = {}
        self._variables = dict(variables or {})
        self._inputs = inputs if inputs is not None else {"main": []}
        self._params = params or {}
        self._credentials = credentials or {}
        # What `refresh_credential` hands out per type, standing in for the
        # IdP; a type absent here has nothing to refresh to (`None`).
        self._refreshed_credentials = refreshed_credentials or {}
        self.credential_refreshes: list[str] = []  # types `refresh_credential` was asked for
        self._model_profiles = model_profiles or {}
        # collection slug -> its ordered member profile names. This was the
        # per-tier rule map until collections superseded the tier table; the
        # shape is unchanged, the keys are no longer a closed three-value set.
        self._model_collections = model_collections or {}
        self._agents = agents or {}  # agent_id -> resolved config (None => unpublished)
        self.agent_calls: list[tuple[str, str | None]] = []  # (agent_id, version_id)
        self._skills = skills or {}  # skill_version_id -> stored version row
        self._tool_runtime = tool_runtime
        self.tool_calls: list[tuple[ToolSpec, dict[str, Any]]] = []  # what `run_tool` accepted
        # Kb_id -> ranked chunks, and detector name -> its verdict.
        self._chunks = chunks or {}
        self._detectors = detectors or {}
        self._function_providers = function_providers or {}
        self._record_sources = record_sources or {}
        # 2.17.0: image name -> what `run_toolbox` returns, and every call it
        # accepted as `(image, params, targets)`.
        self._toolbox_results = dict(toolbox_results or {})
        self.toolbox_calls: list[tuple[str, dict[str, Any], list[str]]] = []
        self._run_url = run_url
        self._run_mode: Literal["live", "test"] = run_mode
        # What `state()` answers — the dict a node suspended with, set
        # by a test that drives `resume`/`poll` directly — and every handle
        # `prepare_resume` gave out, so a test can assert what reached the far
        # side without a real token table.
        self._state = dict(state or {})
        self.resume_handles: list[ResumeHandle] = []
        self.signing_connections: list[str | None] = []
        self.searches: list[dict[str, Any]] = []  # what `knowledge_search` was asked for
        self.checks: list[dict[str, Any]] = []  # what `check` was asked for
        self._binaries: dict[str, bytes] = {}
        self.assets = FakeAssetStore(
            workspace_id=workspace_id, run_id=run_id, binaries=self._binaries
        )
        self._binary_putter = FakeBinaryPutter(workspace_id=workspace_id, binaries=self._binaries)
        self._http: httpx.AsyncClient | None = None
        self._egress_block_private = egress_block_private
        self._egress_allowlist = list(egress_allowlist or [])
        # Left None unless a test opts in, so `knowledge()` raises exactly
        # the way an unconfigured worker does rather than quietly returning
        # nothing — a node test that forgot to seed a corpus should say so.
        self._retriever = retriever
        # The same posture on the write side, for the same reason — an
        # upsert that silently indexed nothing is the failure worth surfacing.
        self._indexer = indexer

    def input_items(self, port: str = "main") -> list[Item]:
        return list(self._inputs.get(port, []))

    def knowledge(self) -> "FakeRetriever":
        if self._retriever is None:
            raise RuntimeError("knowledge is not available in this runtime")
        return self._retriever

    def indexing(self) -> "FakeIndexer":
        if self._indexer is None:
            raise RuntimeError("indexing is not available in this runtime")
        return self._indexer

    def param(self, name: str, item: Item | None = None) -> Any:
        return self._params.get(name)

    async def credential(self, type_: str) -> dict[str, str]:
        return dict(self._credentials[type_])

    async def refresh_credential(
        self, type_: str, rejected: dict[str, str]
    ) -> dict[str, str] | None:
        self.credential_refreshes.append(type_)
        fresh = self._refreshed_credentials.get(type_)
        if fresh is None or fresh.get("access_token") == rejected.get("access_token"):
            return None
        self._credentials[type_] = dict(fresh)
        return dict(fresh)

    def http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient()
        return self._http

    async def validate_egress(self, host: str, port: int = 0) -> None:
        from tamtree_plugin_sdk.http_client import check_egress_host

        await check_egress_host(
            host,
            port or 443,
            block_private=self._egress_block_private,
            egress_allowlist=self._egress_allowlist,
        )

    async def put_binary(
        self, data: bytes, mime_type: str, file_name: str | None = None
    ) -> BinaryRef:
        return await self._binary_putter.put_binary(data, mime_type, file_name)

    async def get_binary(self, ref: BinaryRef) -> bytes:
        return self._binaries[ref.storage_key]

    async def binary_url(self, ref: BinaryRef, *, expires_s: int = 900) -> EnvelopeBinary:
        """A stand-in link: `https://binaries.test/<storage_key>`, or a link
        source's own URL. No signing and no store; enough for a node that
        hands attachments on to see what it sent."""
        from datetime import UTC, datetime, timedelta

        from tamtree_plugin_sdk.items import S3Source, UrlSource

        expires_at = datetime.now(UTC) + timedelta(seconds=expires_s)
        base = EnvelopeBinary(
            url=f"https://binaries.test/{ref.storage_key}?expires={expires_s}",
            expires_at=expires_at,
            file_name=ref.file_name,
            mime_type=ref.mime_type,
            size_bytes=ref.size_bytes or None,
        )
        if isinstance(ref.source, UrlSource):
            return base.model_copy(
                update={"url": ref.source.url, "expires_at": ref.source.expires_at}
            )
        if isinstance(ref.source, S3Source):
            location = EnvelopeS3Location(
                bucket=ref.source.bucket,
                key=ref.source.key,
                region=ref.source.region,
                version_id=ref.source.version_id,
            )
            url = f"https://{ref.source.bucket}.s3.test/{ref.source.key}?expires={expires_s}"
            return base.model_copy(update={"url": url, "s3": location})
        return base

    def report_usage(
        self,
        *,
        tokens_in: int,
        tokens_out: int,
        provider: str = "",
        model: str = "",
        cost_usd: Decimal | None = None,
    ) -> None:
        self.usage.append(
            {
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "provider": provider,
                "model": model,
                "cost_usd": cost_usd,
            }
        )

    def function_provider(self, name: str) -> FunctionProvider | None:
        return self._function_providers.get(name)

    def record_source(self, name: str) -> RecordSource | None:
        return self._record_sources.get(name)

    def run_url(self) -> str | None:
        return self._run_url

    def run_mode(self) -> Literal["live", "test"]:
        return self._run_mode

    async def prepare_resume(
        self, *, max_wait_s: float, signing_connection: str | None = None
    ) -> ResumeHandle:
        """A handle with a recognisable fake URL. No ceiling applies
        here — `TAMTREE_MAX_SUSPEND_S` is the deployment's, not the node's."""
        number = len(self.resume_handles) + 1
        handle = ResumeHandle(
            token_id=f"rt_id_{number}",
            url=f"https://tamtree.test/webhook/resume/rt_fake_{number}",
            expires_at=datetime.now(UTC) + timedelta(seconds=max_wait_s),
        )
        self.resume_handles.append(handle)
        self.signing_connections.append(signing_connection)
        return handle

    def suspend(self, how: CallbackWait | PollWait, *, state: dict[str, Any]) -> NoReturn:
        raise_suspended(how, state)

    def state(self) -> dict[str, Any]:
        return dict(self._state)

    def dry_run(self) -> bool:
        return self._dry_run

    def report_sent(self, record: dict[str, Any]) -> None:
        self.sent = dict(record)

    def report_logs(self, lines: list[str]) -> None:
        """(F): buffer what the step printed. Uncapped here — the
        cap is the engine's, and a node test wants to see what the node
        actually reported rather than what a store would keep of it."""
        self.logs = [*(self.logs or []), *lines]

    def report_findings(self, findings: list[dict[str, Any]]) -> None:
        """2.8.0: buffer what the step found. Uncapped, like `report_logs`."""
        self.findings = [*(self.findings or []), *findings]

    def variables(self) -> dict[str, Any]:
        """The run's variables as of dispatch — a copy, and without this
        step's own writes, exactly as the engine hands them over."""
        return dict(self._variables)

    def set_variable(self, name: str, value: Any) -> None:
        """Buffer a write. `variable_updates` is what the engine lifts
        onto a succeeded step, so a test can assert against it directly."""
        self.variable_updates[name] = value

    async def model_profile(self, name: str | None = None) -> dict[str, Any]:
        if name is not None:
            profile = self._model_profiles.get(name)
            if profile is None:
                raise KeyError(f"no model profile named {name!r}")
            return dict(profile)
        for profile in self._model_profiles.values():
            if profile.get("is_default"):
                return dict(profile)
        raise KeyError("no default model profile configured")

    async def model_route(
        self, *, tier: str | None = None, name: str | None = None
    ) -> list[dict[str, Any]]:
        """Pin (`name`) → model collection (`tier` is its slug) → workspace
        default. Names that do not resolve are skipped, mirroring the real
        resolver; an empty result raises, like `model_profile`."""
        if name is not None:
            return [await self.model_profile(name)]
        if tier is not None and tier in self._model_collections:
            route: list[dict[str, Any]] = []
            for profile_name in self._model_collections[tier]:
                profile = self._model_profiles.get(profile_name)
                if profile is not None:
                    route.append(dict(profile))
            if route:
                return route
        return [await self.model_profile(None)]

    async def resolve_agent(
        self, agent_id: str, *, version_id: str | None = None
    ) -> dict[str, Any] | None:
        # A fake keeps one config per agent, so a pin reads the same
        # one; the call is recorded so a test can see the pin was passed.
        self.agent_calls.append((agent_id, version_id))
        agent = self._agents.get(agent_id)
        return dict(agent) if agent is not None else None

    async def skill_versions(self, skill_version_ids: list[str]) -> list[dict[str, Any]]:
        """Like the real seam: unknown ids simply yield no row, and the order
        is the store's, not the caller's — so a caller that fails to re-order
        by its own id list fails here too."""
        return [dict(self._skills[sid]) for sid in sorted(self._skills) if sid in skill_version_ids]

    async def knowledge_search(
        self,
        kb_id: str,
        query: str,
        *,
        k: int | None = None,
        mode: str | None = None,
        min_score: float | None = None,
        filters: dict[str, Any] | None = None,
        kb_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """The seeded chunks for `kb_id`, truncated to `k` and floored by
        `min_score` so a node's own clamping is exercised. An unknown KB raises,
        like the real retriever; a known KB with no hits is an empty list.

        2.14.0: with `kb_ids`, every named base's chunks, each tagged with its
        `kb_id`, highest score first — a stand-in for fusion, not a model of it."""
        bases = list(kb_ids) if kb_ids else [kb_id]
        for base in bases:
            if base not in self._chunks:
                raise KeyError(f"knowledge base {base!r} not found")
        self.searches.append(
            {
                "kb_id": kb_id,
                "query": query,
                "k": k,
                "mode": mode,
                "min_score": min_score,
                "filters": filters,
                **({"kb_ids": bases} if kb_ids else {}),
            }
        )
        if kb_ids:
            hits = [{**chunk, "kb_id": base} for base in bases for chunk in self._chunks[base]]
            hits.sort(key=lambda chunk: -float(chunk.get("score", 0.0)))
        else:
            hits = [dict(chunk) for chunk in self._chunks[kb_id]]
        if min_score is not None:
            hits = [chunk for chunk in hits if float(chunk.get("score", 0.0)) >= min_score]
        return hits[:k] if k is not None else hits

    async def check(
        self,
        detector: str,
        text: str,
        *,
        direction: str = "out",
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """The seeded verdict for `detector`, filled out to the full dict
        shape. An unregistered name raises — that is an authoring mistake, and
        a node that silently tolerated it would ship a check that never runs."""
        if detector not in self._detectors:
            raise ValueError(
                f"unknown detector {detector!r}; registered: {sorted(self._detectors) or 'none'}"
            )
        self.checks.append({"detector": detector, "text": text, "direction": direction})
        verdict = dict(self._detectors[detector])
        return {
            "action": verdict.get("action", "allow"),
            "detail": verdict.get("detail"),
            "redacted_text": verdict.get("redacted_text"),
            "confidence": float(verdict.get("confidence", 1.0)),
            "detector_error": bool(verdict.get("detector_error", False)),
        }

    async def run_toolbox(
        self, image: str, params: dict[str, Any], targets: list[str]
    ) -> ToolboxResult:
        """The `toolbox_results` entry for `image`, recording the call. Target
        admission is the engine's and is not imitated here: a node test asserts
        what the node asked for, and the engine's own tests cover the refusals."""
        if image not in self._toolbox_results:
            raise RuntimeError("the Toolbox runtime is not configured on this worker")
        self.toolbox_calls.append((image, dict(params), list(targets)))
        return self._toolbox_results[image]

    async def run_tool(self, tool: ToolSpec, input: dict[str, Any]) -> ToolResult:
        """Through a `tool_runtime` handed in at construction. Gates a
        side-effecting spec exactly as the engine does — it runs only with
        `allow_autonomous`, so a node that only ever meets this
        fake still cannot smuggle an approval-gated tool past the rule — and
        records every accepted call in `tool_calls` so a test can assert what the
        node asked for, not merely what came back.

        The key is minted here too, and by the same rule as the engine's
        `_tool_idempotency_key`: a node exercised only against this fake would
        otherwise pass `None` for a side-effecting call and trip the real
        runtime's "idempotency_key is required" only in production."""
        if tool.side_effecting and not tool.allow_autonomous:
            raise ValueError(
                f"tool {tool.id} changes things outside this run and needs approval,"
                ' and a pipeline agent step has no way to ask — turn on "Runs without'
                ' asking" for it on the agent, or use a crew for approval-gated work'
            )
        if self._tool_runtime is None:
            raise RuntimeError("tool runtime is not configured on this worker")
        key: str | None = None
        if tool.side_effecting:
            payload = json.dumps({"tool": tool.id, "input": input}, sort_keys=True, default=str)
            digest = hashlib.sha256(payload.encode()).hexdigest()[:16]
            key = f"{self.run_id}:{self.node_id}:{len(self.tool_calls) + 1}:{digest}"
        self.tool_calls.append((tool, dict(input)))
        return await self._tool_runtime.execute(
            tool,
            input,
            workspace_id=self.workspace_id,
            idempotency_key=key,
            limits=ToolLimits(),
            binary_store=self._binary_putter,
        )


class FakeIngestContext:
    """In-memory `IngestContext` v2 for exercising knowledge sources.

    Every v2 method is observable — `credentials` seeds what `credential()`
    resolves, and `stages` / `children` / `warnings` record what the source
    reported, emitted and skipped — so a source's use of the context is
    assertable without a server.
    """

    def __init__(
        self,
        *,
        workspace_id: str = "ws_test",
        kb_id: str = "kb_test",
        credentials: dict[str, dict[str, str]] | None = None,
        known_kinds: Sequence[str] = (),
    ) -> None:
        self.workspace_id = workspace_id
        self.kb_id = kb_id
        self.objects: dict[str, bytes] = {}
        self.credentials = credentials or {}
        self.stages: list[str] = []
        self.children: list[SourceDocument] = []
        self.warnings: list[str] = []
        # What `emit_child` will accept as a `source_kind`. Empty means "do not
        # check": most source tests care about what was emitted, not about this
        # instance's plugin inventory, and a fake that demanded the inventory be
        # declared would be friction with no defect behind it.
        self.known_kinds = frozenset(known_kinds)

    async def put_object(self, data: bytes, mime_type: str) -> str:
        content_ref = f"ws/{self.workspace_id}/kb/{self.kb_id}/obj_{len(self.objects)}"
        self.objects[content_ref] = data
        return content_ref

    async def credential(self, credential_id: str) -> dict[str, str]:
        """`KeyError` on a miss, matching the real context: a credential in
        another workspace is indistinguishable from one that does not exist."""
        return dict(self.credentials[credential_id])

    def http(self) -> SafeHttpClient:
        return SafeHttpClient()

    async def report_stage(self, stage: str) -> None:
        self.stages.append(stage)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    async def emit_child(self, doc: SourceDocument) -> str:
        """Idempotent on `uri` within the parent, as the server implementation is.

        Refuses a *discovered* child (no `content_ref`) that names no
        `source_kind`, exactly as the server does: such a row is unroutable, and a
        fake that accepted it would let a source's tests pass and its real ingest
        strand documents at `pending` forever.
        """
        if doc.content_ref is None and not doc.source_kind:
            raise ValueError(
                f"discovered child {doc.uri!r} has no content_ref and no source_kind — "
                "nothing would ingest it later"
            )
        if doc.source_kind and self.known_kinds and doc.source_kind not in self.known_kinds:
            raise ValueError(
                f"source_kind {doc.source_kind!r} is not registered here "
                f"(known: {sorted(self.known_kinds)})"
            )
        for index, existing in enumerate(self.children):
            if existing.uri == doc.uri:
                self.children[index] = doc
                return f"child_{index}"
        self.children.append(doc)
        return f"child_{len(self.children) - 1}"


class FakeFunctionConnection:
    """`FunctionConnection` over an in-process transport, for
    `FunctionProviderContract` and a provider's own tests.

    `http()` returns one cached client, as the host's does — which is also what
    lets the contract prove a provider never builds a client of its own: it
    warms this one, then makes constructing any other fail.
    """

    def __init__(
        self,
        *,
        transport: "RecordingTransport | None" = None,
        fields: dict[str, str] | None = None,
        credential_type: str = "https_function",
        connection_id: str = "conn_1",
        workspace_id: str = "ws_a",
        aws: AwsCredentials | None = None,
        identity_tokens: dict[str, str] | None = None,
    ) -> None:
        self.connection_id = connection_id
        self.workspace_id = workspace_id
        self.credential_type = credential_type
        self.fields: dict[str, str] = dict(fields or {})
        self.logger = logging.getLogger(f"tamtree.fake_function_connection.{connection_id}")
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._aws = aws
        self._identity_tokens = dict(identity_tokens or {})
        self.egress_checks: list[tuple[str, int]] = []
        self.identity_audiences: list[str] = []

    @property
    def requests(self) -> list[httpx.Request]:
        return [] if self._transport is None else self._transport.requests

    @property
    def has_transport(self) -> bool:
        """False for a connection staged for a cloud-SDK provider, which never
        reaches `http()` at all."""
        return self._transport is not None

    def http(self) -> httpx.AsyncClient:
        if self._transport is None:
            raise AssertionError("this connection was built without a RecordingTransport")
        if self._client is None:
            self._client = httpx.AsyncClient(transport=self._transport.as_transport())
        return self._client

    async def validate_egress(self, host: str, port: int = 443) -> None:
        self.egress_checks.append((host, port))

    async def identity_token(self, audience: str) -> str:
        self.identity_audiences.append(audience)
        if audience not in self._identity_tokens:
            raise IdentityUnavailable(f"no identity token for audience {audience!r}")
        return self._identity_tokens[audience]

    async def aws_credentials(self, region: str) -> AwsCredentials:
        if self._aws is None:
            raise IdentityUnavailable("this connection has no AWS credentials")
        return self._aws


@dataclasses.dataclass
class FakeSetupContext:
    """`SetupContext` (credential setup) for `CredentialSetupProviderContract`
    and a provider's own tests. `public_fields` is what the host would pass:
    the credential's non-secret fields, generated ones included."""

    public_fields: dict[str, str] = dataclasses.field(default_factory=dict)
    credential_id: str = "cred_1"
    workspace_id: str = "ws_a"
    credential_type: str = "api_key"
    public_url: str = "https://tamtree.example"


if TYPE_CHECKING:
    _fake_setup_context: SetupContext = FakeSetupContext()
