"""Per-Protocol contract-test base classes (§17 intro, §20.5).

Subclass the base for the Protocol you implement, override its `make_*`
factory, name the subclass `Test...`, and pytest runs the conformance suite
against your implementation. Bases are deliberately not collected directly
(no `Test` prefix). `tamtree plugin test` (P9.8) runs exactly these suites.
"""

import inspect
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, ClassVar, Literal

import httpx
import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from tamtree_plugin_sdk.context import ExecutionContext, Node
from tamtree_plugin_sdk.credential_setup import (
    CredentialSetupProvider,
    SetupBlock,
    SetupContext,
)
from tamtree_plugin_sdk.curated import CuratedBackend, CuratedCompileError
from tamtree_plugin_sdk.embeddings import EmbeddingProvider
from tamtree_plugin_sdk.extensions import (
    CredentialProvider,
    DetectorVerdict,
    EvalJudge,
    GuardrailContext,
    GuardrailDetector,
    IngestContext,
    JudgeScore,
    KnowledgeSource,
    MemoryRecord,
    MemoryStore,
    SkillDocument,
    SkillSource,
    SourceDocument,
    TelemetryExporter,
)
from tamtree_plugin_sdk.functions import (
    SYNC_CEILING_S,
    Accepted,
    FunctionConnection,
    FunctionProvider,
    FunctionRef,
    FunctionReply,
    FunctionRequestTooLarge,
    FunctionThrottled,
    FunctionTrustError,
    Invocation,
    PollHandle,
    WaitMode,
)
from tamtree_plugin_sdk.http_client import SafeHttpClient
from tamtree_plugin_sdk.items import BinaryRef, Item
from tamtree_plugin_sdk.knowledge_provider import (
    Deletable,
    HealthCheckable,
    Ingestable,
    IngestDocument,
    KnowledgeProvider,
    ProviderCapabilities,
    ProviderHealth,
    RetrievalRequest,
    Syncable,
)
from tamtree_plugin_sdk.manifest import NodeManifest
from tamtree_plugin_sdk.pipeline import (
    Block,
    ChunkDraft,
    ChunkEnricher,
    Chunker,
    ChunkerConfig,
    DocumentInfo,
    DocumentParser,
    PipelineContext,
    QueryTransform,
    QueryVariant,
)
from tamtree_plugin_sdk.records import (
    RecordConflict,
    RecordFilter,
    RecordMarker,
    RecordNotFound,
    RecordQuery,
    RecordRef,
    RecordSort,
    RecordSource,
)
from tamtree_plugin_sdk.reranker import Reranker
from tamtree_plugin_sdk.search import SearchProvider, SearchResult
from tamtree_plugin_sdk.suspension import (
    STATE_MAX_BYTES,
    PollOutcome,
    ResumeEvent,
    can_poll,
    can_resume,
)
from tamtree_plugin_sdk.testing.fakes import (
    FakeBinaryPutter,
    FakeExecutionContext,
    FakeFunctionConnection,
    FakeIngestContext,
)
from tamtree_plugin_sdk.testing.pipeline import FakePipelineContext
from tamtree_plugin_sdk.tools import ToolLimits, ToolResult, ToolRuntime, ToolSpec

if TYPE_CHECKING:
    from tamtree_plugin_sdk.testing.node_test_kit import NodeTestKit
from tamtree_plugin_sdk.vectorstore import (
    DISTANCE_METRICS,
    AttachableCollections,
    AttachedMapping,
    Chunk,
    ChunkFetchable,
    ChunkIterable,
    CollectionLifecycle,
    CollectionMetricError,
    CollectionWidthError,
    DocumentPrunable,
    NeighborSearchable,
    ScoredChunk,
    StoreProbe,
    VectorStoreAdapter,
)


class GuardrailDetectorContract:
    def make_detector(self) -> GuardrailDetector:
        raise NotImplementedError("override make_detector()")

    def make_context(self, direction: str = "in") -> GuardrailContext:
        return GuardrailContext(
            workspace_id="ws_test",
            direction="in" if direction == "in" else "out",
        )

    def sample_text(self) -> str:
        return "hello world"

    def test_declares_name_and_passes(self) -> None:
        detector = self.make_detector()
        assert isinstance(detector, GuardrailDetector)
        assert isinstance(detector.name, str) and detector.name
        assert detector.passes and detector.passes <= {"in", "out"}

    async def test_check_returns_valid_verdict(self) -> None:
        detector = self.make_detector()
        verdict = await detector.check(self.sample_text(), self.make_context())
        assert isinstance(verdict, DetectorVerdict)
        assert 0.0 <= verdict.confidence <= 1.0
        if verdict.action == "redact":
            assert verdict.redacted_text is not None


class EvalJudgeContract:
    def make_judge(self) -> EvalJudge:
        raise NotImplementedError("override make_judge()")

    def test_declares_name(self) -> None:
        judge = self.make_judge()
        assert isinstance(judge, EvalJudge)
        assert isinstance(judge.name, str) and judge.name

    async def test_score_in_range_with_rationale(self) -> None:
        judge = self.make_judge()
        result = await judge.score("Answer must be polite.", "hi", "hello there", {})
        assert isinstance(result, JudgeScore)
        assert 1.0 <= result.score <= 5.0
        assert result.rationale


class TelemetryExporterContract:
    """OB-D3: a span exporter must build without touching the network.

    `build` runs at process boot, before anything is serving. An exporter that
    dials its collector there turns a wrong endpoint into a failed boot rather
    than a disabled trace pipeline — which is precisely the D7 posture this
    family must not break.
    """

    def make_exporter(self) -> TelemetryExporter:
        raise NotImplementedError("override make_exporter()")

    def test_declares_name(self) -> None:
        exporter = self.make_exporter()
        assert isinstance(exporter, TelemetryExporter)
        assert isinstance(exporter.name, str) and exporter.name

    def test_builds_a_span_exporter_from_plain_settings(self) -> None:
        exporter = self.make_exporter()
        built = exporter.build({})
        assert built is not None
        assert callable(getattr(built, "export", None)), "build() must return a SpanExporter"
        assert callable(getattr(built, "shutdown", None))


class MemoryStoreContract:
    def make_store(self) -> MemoryStore:
        raise NotImplementedError("override make_store()")

    def make_record(self, record_id: str = "m1", scope_key: str = "u1") -> MemoryRecord:
        return MemoryRecord(
            id=record_id,
            scope="user",
            scope_key=scope_key,
            text="prefers concise answers",
            embedding=[1.0, 0.0],
        )

    async def test_write_then_recall(self) -> None:
        store = self.make_store()
        assert isinstance(store, MemoryStore)
        await store.write("ws_a", self.make_record())
        records = await store.recall("ws_a", "user", "u1", [1.0, 0.0], 5)
        assert any(r.id == "m1" for r in records)

    async def test_recall_is_workspace_scoped(self) -> None:
        store = self.make_store()
        await store.write("ws_a", self.make_record())
        assert await store.recall("ws_b", "user", "u1", [1.0, 0.0], 5) == []

    async def test_erase_removes_scope_key(self) -> None:
        store = self.make_store()
        await store.write("ws_a", self.make_record())
        await store.erase("ws_a", scope_key="u1")
        assert await store.recall("ws_a", "user", "u1", [1.0, 0.0], 5) == []


class KnowledgeSourceContract:
    def make_source(self) -> KnowledgeSource:
        raise NotImplementedError("override make_source()")

    def make_ingest_context(self) -> IngestContext:
        return FakeIngestContext()

    def fetch_config(self) -> dict[str, object]:
        return {}

    def test_declares_kind(self) -> None:
        source = self.make_source()
        assert isinstance(source, KnowledgeSource)
        assert isinstance(source.kind, str) and source.kind

    async def test_fetch_yields_source_documents(self) -> None:
        source = self.make_source()
        iterator = await source.fetch(dict(self.fetch_config()), self.make_ingest_context())
        documents = [doc async for doc in iterator]
        assert documents
        assert all(isinstance(doc, SourceDocument) for doc in documents)


class SkillSourceContract:
    def make_source(self) -> SkillSource:
        raise NotImplementedError("override make_source()")

    def fetch_config(self) -> dict[str, object]:
        return {}

    def test_declares_kind(self) -> None:
        source = self.make_source()
        assert isinstance(source, SkillSource)
        assert isinstance(source.kind, str) and source.kind

    async def test_fetch_returns_skill_documents(self) -> None:
        source = self.make_source()
        documents = await source.fetch(dict(self.fetch_config()))
        assert isinstance(documents, list)
        assert all(isinstance(doc, SkillDocument) for doc in documents)


class CredentialProviderContract:
    def make_provider(self) -> CredentialProvider:
        raise NotImplementedError("override make_provider()")

    async def test_put_get_roundtrip(self) -> None:
        provider = self.make_provider()
        assert isinstance(provider, CredentialProvider)
        await provider.put("ws_a", "cred_1", {"token": "s3cret"})
        assert await provider.get("ws_a", "cred_1") == {"token": "s3cret"}

    async def test_get_accepts_run_id(self) -> None:
        # SEC-H1 decrypt-access audit: run-scoped fetches pass `run_id`;
        # a provider may ignore it but must accept the keyword.
        provider = self.make_provider()
        await provider.put("ws_a", "cred_1", {"token": "s3cret"})
        assert await provider.get("ws_a", "cred_1", run_id="run-1") == {"token": "s3cret"}

    async def test_get_is_workspace_scoped(self) -> None:
        provider = self.make_provider()
        await provider.put("ws_a", "cred_1", {"token": "s3cret"})
        with pytest.raises(KeyError):
            await provider.get("ws_b", "cred_1")

    async def test_delete_removes(self) -> None:
        provider = self.make_provider()
        await provider.put("ws_a", "cred_1", {"token": "s3cret"})
        await provider.delete("ws_a", "cred_1")
        with pytest.raises(KeyError):
            await provider.get("ws_a", "cred_1")


class ToolRuntimeContract:
    def make_runtime(self) -> ToolRuntime:
        raise NotImplementedError("override make_runtime()")

    def make_tool(self, *, side_effecting: bool = False) -> ToolSpec:
        return ToolSpec(
            id="tool_echo",
            kind="native",
            side_effecting=side_effecting,
            entrypoint="echo",
        )

    async def test_execute_returns_result(self) -> None:
        runtime = self.make_runtime()
        assert isinstance(runtime, ToolRuntime)
        result = await runtime.execute(
            self.make_tool(),
            {"message": "hi"},
            workspace_id="ws_a",
            idempotency_key=None,
            limits=ToolLimits(),
        )
        assert isinstance(result, ToolResult)
        assert result.duration_ms >= 0

    async def test_refuses_side_effecting_without_key(self) -> None:
        runtime = self.make_runtime()
        with pytest.raises(ValueError):
            await runtime.execute(
                self.make_tool(side_effecting=True),
                {"message": "hi"},
                workspace_id="ws_a",
                idempotency_key=None,
                limits=ToolLimits(),
            )

    async def test_deduplicates_on_replay(self) -> None:
        runtime = self.make_runtime()
        tool = self.make_tool(side_effecting=True)
        first = await runtime.execute(
            tool,
            {"message": "hi"},
            workspace_id="ws_a",
            idempotency_key="run1:1:tc1",
            limits=ToolLimits(),
        )
        replay = await runtime.execute(
            tool,
            {"message": "hi"},
            workspace_id="ws_a",
            idempotency_key="run1:1:tc1",
            limits=ToolLimits(),
        )
        assert first.deduplicated is False
        assert replay.deduplicated is True
        assert replay.output == first.output

    async def test_execute_accepts_binary_store(self) -> None:
        """P14 T6 (§17.6, CONTRACTS_VERSION 1.2.0): every conforming runtime
        must accept the `binary_store` handle — additive, so tools that
        never emit binary keep working unchanged."""
        runtime = self.make_runtime()
        putter = FakeBinaryPutter(workspace_id="ws_a", binaries={})
        result = await runtime.execute(
            self.make_tool(),
            {"message": "hi"},
            workspace_id="ws_a",
            idempotency_key=None,
            limits=ToolLimits(),
            binary_store=putter,
        )
        assert isinstance(result, ToolResult)
        assert isinstance(result.binary, dict)

    async def test_tool_result_binary_round_trips_json(self) -> None:
        """The idempotency cache stores `ToolResult.model_dump(mode="json")`
        (§17.8) — a `binary` ref must survive that round trip unchanged."""
        ref = BinaryRef(
            id="b1", mime_type="image/png", size_bytes=10, storage_key="ws/ws_a/binary/b1"
        )
        result = ToolResult(ok=True, output={}, error=None, duration_ms=1, binary={"image": ref})
        restored = ToolResult.model_validate(result.model_dump(mode="json"))
        assert restored == result


class CuratedBackendContract:
    """Conformance for `tamtree.curated_backends` (D11).

    A curated backend's whole security claim is that a preset compiles bounded,
    already-validated params into a **fixed argv** — so these tests are about
    that claim rather than about whether the render looks right. They run with
    no binary installed and no sandbox: `compile` is pure by contract, which is
    what makes conformance checkable in a unit test at all.
    """

    def make_backend(self) -> CuratedBackend:
        raise NotImplementedError("override make_backend()")

    def sample_params(self, preset: str) -> dict[str, object]:
        """Valid params for one preset. The default — nothing — is right for a
        preset whose every field is optional; override for any that requires
        one, or its compile tests skip rather than lie about having passed."""
        return {}

    def sample_inputs(self, preset: str) -> list[str]:
        """Workdir-relative input paths handed to `compile`, in order."""
        return ["input-0.bin"]

    def test_declares_an_id_presets_and_limits(self) -> None:
        backend = self.make_backend()
        assert isinstance(backend, CuratedBackend)
        assert isinstance(backend.id, str) and backend.id
        assert backend.presets, "a backend with no presets can run nothing"
        limits = backend.limits
        assert limits.timeout_s > 0 and limits.memory_mb > 0 and limits.fsize_bytes > 0

    def test_every_preset_is_keyed_by_its_own_name(self) -> None:
        """The map key is what a `ToolSpec` names; a preset whose `name`
        disagrees is reachable under one spelling and reports the other."""
        backend = self.make_backend()
        for key, preset in backend.presets.items():
            assert preset.name == key, f"preset {key!r} calls itself {preset.name!r}"

    def test_params_are_validated_before_any_argv_exists(self) -> None:
        """`params_model` is the security boundary — it must be a pydantic model
        that refuses an unknown knob rather than carrying it into `compile`."""
        backend = self.make_backend()
        for preset in backend.presets.values():
            model = preset.params_model
            assert issubclass(model, BaseModel)
            with pytest.raises(ValidationError):
                model(**{"__not_a_real_knob__": "; rm -rf /"})

    def test_compile_returns_a_fixed_argv_and_one_output(self) -> None:
        backend = self.make_backend()
        for name, preset in backend.presets.items():
            params = preset.params_model(**self.sample_params(name))
            try:
                command = preset.compile(
                    binary="/usr/bin/tool", inputs=self.sample_inputs(name), params=params
                )
            except CuratedCompileError:
                pytest.skip(f"preset {name!r} needs different sample inputs")
            assert isinstance(command.argv, list) and command.argv
            assert all(isinstance(arg, str) for arg in command.argv)
            assert command.argv[0] == "/usr/bin/tool", "argv[0] is the resolved binary"
            output = command.output
            assert output.rel_path and "/" not in output.rel_path, (
                "the output stays at the workdir root — the sandbox creates no subdirectory"
            )
            assert output.attachment and output.mime

    def test_compile_is_pure(self) -> None:
        """Two compiles of the same params produce the same argv. A backend that
        stamped a timestamp or a temp path into argv would make a render
        unreproducible and its idempotency key a lie."""
        backend = self.make_backend()
        for name, preset in backend.presets.items():
            params = preset.params_model(**self.sample_params(name))
            try:
                first = preset.compile(
                    binary="/usr/bin/tool", inputs=self.sample_inputs(name), params=params
                )
                second = preset.compile(
                    binary="/usr/bin/tool", inputs=self.sample_inputs(name), params=params
                )
            except CuratedCompileError:
                pytest.skip(f"preset {name!r} needs different sample inputs")
            assert first.argv == second.argv


class VectorStoreAdapterContract:
    #: Fresh tenant ids for every test (Phase 7), so the suite can run against
    #: a real, shared store without one test reading another's writes.
    ws_a: str = "ws_a"
    ws_b: str = "ws_b"
    kb1: str = "kb1"
    kb2: str = "kb2"

    @pytest.fixture(autouse=True)
    def _fresh_tenants(self) -> None:
        import uuid

        run = uuid.uuid4().hex[:10]
        self.ws_a, self.ws_b = f"wsa{run}", f"wsb{run}"
        self.kb1, self.kb2 = f"kba{run}", f"kbb{run}"

    def make_adapter(self) -> VectorStoreAdapter:
        raise NotImplementedError("override make_adapter()")

    def make_chunk(self, chunk_id: str, text: str, embedding: list[float]) -> Chunk:
        return Chunk(id=chunk_id, document_id="doc1", ord=0, text=text, embedding=embedding)

    async def _seed(self, adapter: VectorStoreAdapter) -> None:
        await adapter.ensure_collection(self.ws_a, self.kb1, 2)
        await adapter.upsert(
            self.ws_a,
            self.kb1,
            [
                self.make_chunk("c1", "green tea brewing guide", [1.0, 0.0]),
                self.make_chunk("c2", "black coffee roasting notes", [0.0, 1.0]),
            ],
        )

    # -- the behaviour every store shares (Phase 7: one suite, from the server's) --
    #
    # Written against a store's *behaviour*, so a plugin is held to what core
    # relies on: ranking, idempotent upserts, k, alpha, explain, filters,
    # tenancy and widths. `make_tenant` and `established_dim` are the two
    # hooks a store with referential constraints or a recorded width overrides.

    #: A dim-4 corpus: distinct one-hot vectors and disjoint keyword content,
    #: so each mode has one unambiguous best hit.
    CAT: ClassVar[str] = "the cat sat on the warm mat"
    DOG: ClassVar[str] = "a dog barked loudly at the moon"
    REV: ClassVar[str] = "quarterly revenue exceeded every forecast"

    async def make_tenant(self) -> tuple[str, str, str]:
        """A fresh (workspace_id, kb_id, document_id) the adapter may write to.
        Override where a store needs rows seeded first."""
        import uuid

        return str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())

    async def established_dim(self, workspace_id: str, kb_id: str) -> int | None:
        """The width `ensure_collection` recorded, or `None` when the store
        keeps no separately observable record (that assertion is then skipped)."""
        return None

    @staticmethod
    def _corpus_chunk(doc: str, ordinal: int, txt: str, embedding: list[float]) -> Chunk:
        import uuid

        return Chunk(
            id=str(uuid.uuid4()),
            document_id=doc,
            ord=ordinal,
            text=txt,
            embedding=embedding,
            metadata={"ord": ordinal},
        )

    async def _seed_corpus(self) -> tuple[VectorStoreAdapter, str, str, str, list[Chunk]]:
        adapter = self.make_adapter()
        ws, kb, doc = await self.make_tenant()
        await adapter.ensure_collection(ws, kb, 4)
        chunks = [
            self._corpus_chunk(doc, 0, self.CAT, [1.0, 0.0, 0.0, 0.0]),
            self._corpus_chunk(doc, 1, self.DOG, [0.0, 1.0, 0.0, 0.0]),
            self._corpus_chunk(doc, 2, self.REV, [0.0, 0.0, 1.0, 0.0]),
        ]
        await adapter.upsert(ws, kb, chunks)
        return adapter, ws, kb, doc, chunks

    async def _seed_labeled_corpus(self) -> tuple[VectorStoreAdapter, str, str]:
        """Four chunks sharing the keyword `annual`, split across a `lang` tag —
        two `en`, two `fr` — each with a distinct one-hot embedding."""
        import uuid

        adapter = self.make_adapter()
        ws, kb, doc = await self.make_tenant()
        await adapter.ensure_collection(ws, kb, 4)
        labels = [
            ("en", "annual report summary", [1.0, 0.0, 0.0, 0.0]),
            ("en", "annual budget outline", [0.0, 1.0, 0.0, 0.0]),
            ("fr", "annual rapport global", [0.0, 0.0, 1.0, 0.0]),
            ("fr", "annual document final", [0.0, 0.0, 0.0, 1.0]),
        ]
        chunks = [
            Chunk(
                id=str(uuid.uuid4()),
                document_id=doc,
                ord=i,
                text=txt,
                embedding=emb,
                metadata={"lang": lang},
            )
            for i, (lang, txt, emb) in enumerate(labels)
        ]
        await adapter.upsert(ws, kb, chunks)
        return adapter, ws, kb

    async def test_keyword_search_finds_the_best_match_among_many_common_word_matches(self) -> None:
        """A question full of common words still ranks the one chunk about its
        subject first, however many chunks share only the common words, and
        wherever that chunk sits in the store's own order."""
        adapter = self.make_adapter()
        ws, kb, doc = await self.make_tenant()
        await adapter.ensure_collection(ws, kb, 4)
        filler = [
            self._corpus_chunk(
                doc,
                n,
                f"this is the note for day {n} and it is the usual policy",
                [0.0, 0.0, 0.0, 1.0],
            )
            for n in range(150)
        ]
        refund = self._corpus_chunk(
            doc, 150, "how a refund works: our refund policy for returns", [1.0, 0.0, 0.0, 0.0]
        )
        await adapter.upsert(ws, kb, [*filler, refund])

        hits = await adapter.keyword_search(ws, kb, "what is the refund policy", 5)

        assert hits and hits[0].chunk.id == refund.id

    async def test_dense_keyword_hybrid_find_the_right_chunk(self) -> None:
        adapter, ws, kb, _doc, chunks = await self._seed_corpus()

        dense = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 3)
        assert dense and dense[0].chunk.id == chunks[0].id
        assert dense[0].score >= dense[-1].score  # sane descending order

        keyword = await adapter.keyword_search(ws, kb, "revenue forecast", 5)
        assert keyword and keyword[0].chunk.id == chunks[2].id

        hybrid = await adapter.hybrid_search(ws, kb, "cat", [1.0, 0.0, 0.0, 0.0], 3)
        assert hybrid and hybrid[0].chunk.id == chunks[0].id

    async def test_ensure_collection_records_dim(self) -> None:
        adapter = self.make_adapter()
        ws, kb, _doc = await self.make_tenant()
        await adapter.ensure_collection(ws, kb, 4)
        recorded = await self.established_dim(ws, kb)
        if recorded is not None:
            assert recorded == 4

    async def test_a_populated_collection_is_never_dropped_for_another_width(self) -> None:
        """Indexing one document at a new width used to drop the collection, and
        every other document's vectors with it. A populated collection refuses."""
        adapter = self.make_adapter()
        ws, kb, doc = await self.make_tenant()
        await adapter.ensure_collection(ws, kb, 4)
        kept = self._corpus_chunk(doc, 0, "kept text", [1.0, 0.0, 0.0, 0.0])
        await adapter.upsert(ws, kb, [kept])

        with pytest.raises(CollectionWidthError) as refused:
            await adapter.ensure_collection(ws, kb, 8)

        assert (refused.value.stored_dim, refused.value.requested_dim) == (4, 8)
        hits = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5)
        assert [hit.chunk.id for hit in hits] == [kept.id]

    async def test_an_empty_collection_is_dropped_to_take_a_new_width(self) -> None:
        """2.17.0: `ensure_collection` refuses even an empty collection of another
        width. A re-index that switches models drops it (`CollectionLifecycle`)."""
        adapter = self.make_adapter()
        ws, kb, doc = await self.make_tenant()
        await adapter.ensure_collection(ws, kb, 4)
        await adapter.upsert(ws, kb, [self._corpus_chunk(doc, 0, "old", [1.0, 0.0, 0.0, 0.0])])
        await adapter.delete(ws, kb)
        with pytest.raises(CollectionWidthError):
            await adapter.ensure_collection(ws, kb, 8)

        if not isinstance(adapter, CollectionLifecycle):
            pytest.skip("adapter is not CollectionLifecycle")
        await adapter.drop(ws, kb)
        await adapter.ensure_collection(ws, kb, 8)
        new = self._corpus_chunk(doc, 0, "new", [0.0] * 7 + [1.0])
        await adapter.upsert(ws, kb, [new])

        hits = await adapter.dense_search(ws, kb, [0.0] * 7 + [1.0], 5)
        assert [hit.chunk.id for hit in hits] == [new.id]
        recorded = await self.established_dim(ws, kb)
        if recorded is not None:
            assert recorded == 8

    async def test_pruning_keeps_what_was_just_written_and_nothing_else(self) -> None:
        """1.7 (`DocumentPrunable`): a re-index upserts the new chunks, then deletes
        the document's others. Another document's chunks are never touched."""
        adapter = self.make_adapter()
        if not isinstance(adapter, DocumentPrunable):
            pytest.skip("adapter is not DocumentPrunable")
        ws, kb, doc = await self.make_tenant()
        await adapter.ensure_collection(ws, kb, 4)
        old = self._corpus_chunk(doc, 0, "old wording", [1.0, 0.0, 0.0, 0.0])
        new = self._corpus_chunk(doc, 0, "new wording", [0.0, 1.0, 0.0, 0.0])
        other = self._corpus_chunk("another-document", 0, "unrelated", [0.0, 0.0, 1.0, 0.0])
        await adapter.upsert(ws, kb, [old, other])
        await adapter.upsert(ws, kb, [new])

        await adapter.delete_document_except(ws, kb, doc, [new.id])

        hits = await adapter.dense_search(ws, kb, [0.5, 0.5, 0.5, 0.0], 10)
        assert sorted(hit.chunk.id for hit in hits) == sorted([new.id, other.id])

    async def test_upsert_twice_updates_not_duplicates(self) -> None:
        adapter = self.make_adapter()
        ws, kb, doc = await self.make_tenant()
        await adapter.ensure_collection(ws, kb, 4)
        chunk = self._corpus_chunk(doc, 0, "original text", [1.0, 0.0, 0.0, 0.0])
        await adapter.upsert(ws, kb, [chunk])
        # Same id, new content — an update, not a second row.
        updated = chunk.model_copy(update={"text": "revised text"})
        await adapter.upsert(ws, kb, [updated])
        results = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 10)
        assert len(results) == 1
        assert results[0].chunk.text == "revised text"

    async def test_empty_kb_returns_empty(self) -> None:
        adapter = self.make_adapter()
        ws, kb, _doc = await self.make_tenant()
        await adapter.ensure_collection(ws, kb, 4)
        assert await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5) == []
        assert await adapter.keyword_search(ws, kb, "anything", 5) == []
        assert await adapter.hybrid_search(ws, kb, "anything", [1.0, 0.0, 0.0, 0.0], 5) == []

    async def test_hybrid_respects_k(self) -> None:
        adapter, ws, kb, _doc, _chunks = await self._seed_corpus()
        fused = await adapter.hybrid_search(ws, kb, "cat dog revenue", [1.0, 0.0, 0.0, 0.0], 2)
        assert len(fused) <= 2

    async def test_alpha_none_is_ranking_identical_to_no_alpha(self) -> None:
        """BC1 at the adapter boundary: an existing KB has a NULL alpha, and passing
        that through must not perturb a single position of the ranking."""
        adapter, ws, kb, _doc, _chunks = await self._seed_corpus()
        query, embedding = "cat revenue", [1.0, 0.0, 0.0, 0.0]

        legacy = await adapter.hybrid_search(ws, kb, query, embedding, 3)
        explicit_none = await adapter.hybrid_search(ws, kb, query, embedding, 3, alpha=None)
        assert [s.chunk.id for s in explicit_none] == [s.chunk.id for s in legacy]

    async def test_alpha_extremes_match_single_mode_orderings(self) -> None:
        """alpha=1 collapses hybrid onto the dense ordering, alpha=0 onto keyword.

        Asserted as a prefix rather than an equality, because at an extreme the
        zero-weighted list still contributes *candidates* — scored 0, but present —
        that the corresponding single-mode search never returns at all. What has to
        agree is the weighted part of the ranking: everything a user actually reads
        at the top of the list.

        The query vector deliberately has a distinct component per corpus chunk.
        The suite's usual one-hot probe is equidistant from the two chunks it does
        not name, and `dense_search` breaks that tie by whatever order the store
        hands back, so a comparison against it would be asserting on chance rather
        than on the weighting.
        """
        adapter, ws, kb, _doc, _chunks = await self._seed_corpus()
        query, embedding = "cat revenue", [1.0, 0.5, 0.25, 0.0]

        dense = await adapter.dense_search(ws, kb, embedding, 3)
        dense_weighted = await adapter.hybrid_search(ws, kb, query, embedding, 3, alpha=1.0)
        assert [s.chunk.id for s in dense_weighted][: len(dense)] == [s.chunk.id for s in dense]

        keyword = await adapter.keyword_search(ws, kb, query, 3)
        keyword_weighted = await adapter.hybrid_search(ws, kb, query, embedding, 3, alpha=0.0)
        assert [s.chunk.id for s in keyword_weighted][: len(keyword)] == [
            s.chunk.id for s in keyword
        ]

    async def test_explain_populates_ranks_and_is_off_by_default(self) -> None:
        adapter, ws, kb, _doc, _chunks = await self._seed_corpus()
        query, embedding = "cat revenue", [1.0, 0.0, 0.0, 0.0]

        plain = await adapter.hybrid_search(ws, kb, query, embedding, 3)
        assert all(s.debug is None for s in plain)

        explained = await adapter.hybrid_search(ws, kb, query, embedding, 3, explain=True)
        assert explained
        for scored in explained:
            assert scored.debug is not None
            dense_rank = scored.debug["dense_rank"]
            keyword_rank = scored.debug["keyword_rank"]
            # A chunk in the fused result matched at least one list, and any rank it
            # does carry is a real 1-based position — never 0, never a sentinel.
            assert dense_rank is not None or keyword_rank is not None
            assert all(rank is None or rank >= 1 for rank in (dense_rank, keyword_rank))

    async def test_tuning_params_do_not_break_tenant_isolation(self) -> None:
        """The tuning params are not a way around §7.1 — re-run the leakage check
        with each of them set."""
        adapter, ws_a, kb_a, _doc, _chunks = await self._seed_corpus()
        ws_b, _kb_b, _doc_b = await self.make_tenant()
        # Tenant A still retrieves through the tuned path, so an empty result for
        # tenant B below is isolation rather than the params breaking the search.
        assert await adapter.hybrid_search(
            ws_a, kb_a, "cat", [1.0, 0.0, 0.0, 0.0], 5, alpha=0.5, explain=True
        )
        for alpha in (0.0, 0.5, 1.0):
            assert (
                await adapter.hybrid_search(
                    ws_b, kb_a, "cat", [1.0, 0.0, 0.0, 0.0], 5, alpha=alpha, explain=True
                )
                == []
            )
        assert await adapter.dense_search(ws_b, kb_a, [1.0, 0.0, 0.0, 0.0], 5, metric="l2") == []

    async def test_metadata_filter_narrows_every_mode(self) -> None:
        """A `{lang: en}` filter restricts dense, keyword, and hybrid to en chunks —
        even when the nearest vector / a matching keyword is on an fr chunk."""
        adapter, ws, kb = await self._seed_labeled_corpus()
        en = {"lang": "en"}

        # Dense query points straight at an fr chunk; the filter still returns en only.
        dense = await adapter.dense_search(ws, kb, [0.0, 0.0, 1.0, 0.0], 5, en)
        assert dense and all(s.chunk.metadata.get("lang") == "en" for s in dense)

        keyword = await adapter.keyword_search(ws, kb, "annual", 5, en)
        assert len(keyword) == 2 and all(s.chunk.metadata.get("lang") == "en" for s in keyword)

        hybrid = await adapter.hybrid_search(ws, kb, "annual", [0.0, 0.0, 1.0, 0.0], 5, en)
        assert hybrid and all(s.chunk.metadata.get("lang") == "en" for s in hybrid)

        # Sanity: without the filter, fr chunks are reachable (the filter is doing work).
        unfiltered = await adapter.keyword_search(ws, kb, "annual", 5)
        assert any(s.chunk.metadata.get("lang") == "fr" for s in unfiltered)

    async def test_dense_search_finds_upserted_chunk(self) -> None:
        adapter = self.make_adapter()
        assert isinstance(adapter, VectorStoreAdapter)
        await self._seed(adapter)
        results = await adapter.dense_search(self.ws_a, self.kb1, [1.0, 0.0], 5)
        assert results and results[0].chunk.id == "c1"
        assert all(isinstance(r, ScoredChunk) for r in results)

    async def test_search_returns_the_text_and_metadata_it_was_given(self) -> None:
        """2.14.0 (ADR D1): the store is the only place a chunk's text lives.
        Tamtree keeps no copy, so a store that held only vectors and ids would
        answer every search with nothing to read."""
        adapter = self.make_adapter()
        await adapter.ensure_collection(self.ws_a, self.kb1, 2)
        chunk = self.make_chunk("c9", "the text must come back", [1.0, 0.0])
        chunk = chunk.model_copy(update={"metadata": {"page": 3, "tag": "kept"}})
        await adapter.upsert(self.ws_a, self.kb1, [chunk])
        (hit,) = [r for r in await adapter.dense_search(self.ws_a, self.kb1, [1.0, 0.0], 5)]
        assert hit.chunk.text == "the text must come back"
        assert hit.chunk.metadata.get("page") == 3 and hit.chunk.metadata.get("tag") == "kept"

    async def test_keyword_search_finds_upserted_chunk(self) -> None:
        adapter = self.make_adapter()
        await self._seed(adapter)
        results = await adapter.keyword_search(self.ws_a, self.kb1, "coffee", 5)
        assert any(r.chunk.id == "c2" for r in results)

    async def test_hybrid_search_returns_fused_results(self) -> None:
        adapter = self.make_adapter()
        await self._seed(adapter)
        results = await adapter.hybrid_search(self.ws_a, self.kb1, "green tea", [1.0, 0.0], 5)
        assert results and results[0].chunk.id == "c1"

    async def test_iter_chunks_reads_back_every_chunk_in_order(self) -> None:
        """2.14.0 optional `ChunkIterable`: skipped for a store without it."""
        adapter = self.make_adapter()
        if not isinstance(adapter, ChunkIterable):
            pytest.skip("adapter does not implement ChunkIterable")
        await self._seed(adapter)
        chunks = [chunk async for chunk in adapter.iter_chunks(self.ws_a, self.kb1)]
        assert {chunk.id for chunk in chunks} == {"c1", "c2"}
        assert all(chunk.text for chunk in chunks)
        only = [c async for c in adapter.iter_chunks(self.ws_a, self.kb1, document_id="nope")]
        assert only == []
        assert [c async for c in adapter.iter_chunks(self.ws_b, self.kb1)] == []

    async def test_tenant_isolation_is_unbypassable(self) -> None:
        adapter = self.make_adapter()
        await self._seed(adapter)
        await adapter.ensure_collection(self.ws_b, self.kb1, 2)
        assert await adapter.dense_search(self.ws_b, self.kb1, [1.0, 0.0], 5) == []
        assert await adapter.keyword_search(self.ws_b, self.kb1, "green", 5) == []

    async def test_delete_by_chunk_ids(self) -> None:
        adapter = self.make_adapter()
        await self._seed(adapter)
        await adapter.delete(self.ws_a, self.kb1, chunk_ids=["c1"])
        results = await adapter.dense_search(self.ws_a, self.kb1, [1.0, 0.0], 5)
        assert all(r.chunk.id != "c1" for r in results)

    async def test_delete_by_document_id(self) -> None:
        adapter = self.make_adapter()
        await self._seed(adapter)
        await adapter.delete(self.ws_a, self.kb1, document_id="doc1")
        assert await adapter.dense_search(self.ws_a, self.kb1, [1.0, 0.0], 5) == []

    # -- P3.2 (D-K4): optional neighbour expansion ----------------------------
    #
    # Skipped, never failed, for an adapter that does not declare
    # `NeighborSearchable`. The capability is optional by design — a store
    # without it degrades to no surrounding context — so demanding it here would
    # make a conformant adapter look broken. An adapter that *does* declare it
    # is held to the full contract, which is the point of testing it at all.

    async def _seed_ordered(self, adapter: VectorStoreAdapter) -> None:
        await adapter.ensure_collection(self.ws_a, self.kb1, 2)
        await adapter.upsert(
            self.ws_a,
            self.kb1,
            [
                Chunk(
                    id=f"n{i}", document_id="doc1", ord=i, text=f"piece {i}", embedding=[1.0, 0.0]
                )
                for i in range(5)
            ],
        )

    async def test_get_neighbors_returns_the_window_around_a_chunk(self) -> None:
        adapter = self.make_adapter()
        if not isinstance(adapter, NeighborSearchable):
            pytest.skip("adapter does not declare NeighborSearchable")
        await self._seed_ordered(adapter)
        neighbors = await adapter.get_neighbors(self.ws_a, self.kb1, "doc1", 2, 1)
        # Ordered by position, and the hit itself excluded — the caller has it.
        assert [c.ord for c in neighbors] == [1, 3]

    async def test_get_neighbors_clips_at_the_document_edges(self) -> None:
        adapter = self.make_adapter()
        if not isinstance(adapter, NeighborSearchable):
            pytest.skip("adapter does not declare NeighborSearchable")
        await self._seed_ordered(adapter)
        assert [c.ord for c in await adapter.get_neighbors(self.ws_a, self.kb1, "doc1", 0, 2)] == [
            1,
            2,
        ]
        assert [c.ord for c in await adapter.get_neighbors(self.ws_a, self.kb1, "doc1", 4, 2)] == [
            2,
            3,
        ]

    async def test_get_neighbors_at_radius_zero_returns_nothing(self) -> None:
        adapter = self.make_adapter()
        if not isinstance(adapter, NeighborSearchable):
            pytest.skip("adapter does not declare NeighborSearchable")
        await self._seed_ordered(adapter)
        assert await adapter.get_neighbors(self.ws_a, self.kb1, "doc1", 2, 0) == []

    async def test_get_neighbors_cannot_cross_a_tenant_boundary(self) -> None:
        """BC3 on the new query path: `document_id` reaches this method from a
        chunk a filter selected, so scoping has to hold here too."""
        adapter = self.make_adapter()
        if not isinstance(adapter, NeighborSearchable):
            pytest.skip("adapter does not declare NeighborSearchable")
        await self._seed_ordered(adapter)
        await adapter.ensure_collection(self.ws_b, self.kb1, 2)
        assert await adapter.get_neighbors(self.ws_b, self.kb1, "doc1", 2, 2) == []

    # -- P10.2 (D-K13): optional fetch-by-id ----------------------------------
    #
    # Skipped rather than failed for an adapter that does not declare
    # `ChunkFetchable`, on the same terms as the neighbour block above: the
    # capability is optional, a store without it degrades to no graph expansion,
    # and one that declares it is held to the whole contract.

    async def test_get_chunks_returns_the_named_chunks(self) -> None:
        adapter = self.make_adapter()
        if not isinstance(adapter, ChunkFetchable):
            pytest.skip("adapter does not declare ChunkFetchable")
        await self._seed_ordered(adapter)
        fetched = await adapter.get_chunks(self.ws_a, self.kb1, ["n1", "n3"])
        assert sorted(chunk.id for chunk in fetched) == ["n1", "n3"]

    async def test_get_chunks_drops_ids_it_does_not_have(self) -> None:
        """A chunk deleted since the graph was built is a stale edge, not a bad
        request — raising would make an ordinary reingest look like an outage."""
        adapter = self.make_adapter()
        if not isinstance(adapter, ChunkFetchable):
            pytest.skip("adapter does not declare ChunkFetchable")
        await self._seed_ordered(adapter)
        fetched = await adapter.get_chunks(self.ws_a, self.kb1, ["n1", "gone"])
        assert [chunk.id for chunk in fetched] == ["n1"]
        assert await adapter.get_chunks(self.ws_a, self.kb1, []) == []

    async def test_get_chunks_cannot_cross_a_tenant_boundary(self) -> None:
        """BC3, and it bites harder here than on `get_neighbors`: these ids come
        from `kb_chunk_entities`, a different table, so the scoping cannot be
        inherited from whatever selected them."""
        adapter = self.make_adapter()
        if not isinstance(adapter, ChunkFetchable):
            pytest.skip("adapter does not declare ChunkFetchable")
        await self._seed_ordered(adapter)
        await adapter.ensure_collection(self.ws_b, self.kb1, 2)
        assert await adapter.get_chunks(self.ws_b, self.kb1, ["n1", "n2"]) == []


class CollectionLifecycleContract:
    """`CollectionLifecycle` conformance (2.17.0, index generations).

    Subclass it beside `VectorStoreAdapterContract` and override
    `make_adapter`. Every test works in a workspace of its own, so a suite run
    against a shared store does not trip over another test's collections.
    """

    def make_adapter(self) -> VectorStoreAdapter:
        raise NotImplementedError("override make_adapter()")

    def _lifecycle(self) -> Any:
        adapter = self.make_adapter()
        assert isinstance(adapter, CollectionLifecycle), "adapter is not a CollectionLifecycle"
        return adapter

    @staticmethod
    def _workspace() -> str:
        import uuid

        return f"ws-{uuid.uuid4().hex[:12]}"

    @staticmethod
    def _chunk(chunk_id: str, embedding: list[float], *, document_id: str = "doc1") -> Chunk:
        return Chunk(
            id=chunk_id,
            document_id=document_id,
            ord=0,
            text=f"text {chunk_id}",
            embedding=embedding,
        )

    async def test_create_then_describe(self) -> None:
        adapter, ws = self._lifecycle(), self._workspace()
        assert await adapter.describe(ws, "kb1") is None
        await adapter.create(ws, "kb1", 3, "cosine")
        info = await adapter.describe(ws, "kb1")
        assert info is not None
        assert (info.dim, info.count) == (3, 0)
        assert info.metric in (None, "cosine")

    async def test_create_is_idempotent_even_when_raced(self) -> None:
        import asyncio

        adapter, ws = self._lifecycle(), self._workspace()
        await asyncio.gather(*(adapter.create(ws, "kb1", 3, "cosine") for _ in range(4)))
        await adapter.create(ws, "kb1", 3, "cosine")
        info = await adapter.describe(ws, "kb1")
        assert info is not None and info.dim == 3

    async def test_another_width_is_refused_and_nothing_is_dropped(self) -> None:
        adapter, ws = self._lifecycle(), self._workspace()
        await adapter.create(ws, "kb1", 2, "cosine")
        await adapter.upsert(ws, "kb1", [self._chunk("c1", [1.0, 0.0])])
        with pytest.raises(CollectionWidthError):
            await adapter.create(ws, "kb1", 4, "cosine")
        # Not even an empty one is recreated by `ensure_collection` (2.17.0).
        await adapter.delete(ws, "kb1")
        with pytest.raises(CollectionWidthError):
            await adapter.ensure_collection(ws, "kb1", 4)
        info = await adapter.describe(ws, "kb1")
        assert info is not None and info.dim == 2

    async def test_another_metric_is_refused(self) -> None:
        adapter, ws = self._lifecycle(), self._workspace()
        await adapter.create(ws, "kb1", 2, "cosine")
        info = await adapter.describe(ws, "kb1")
        assert info is not None
        if info.metric is None:
            pytest.skip("store does not report its metric")
        with pytest.raises(CollectionMetricError):
            await adapter.create(ws, "kb1", 2, "l2")

    async def test_count_follows_writes(self) -> None:
        adapter, ws = self._lifecycle(), self._workspace()
        assert await adapter.count(ws, "kb1") == 0
        await adapter.create(ws, "kb1", 2, "cosine")
        await adapter.upsert(
            ws, "kb1", [self._chunk("c1", [1.0, 0.0]), self._chunk("c2", [0.0, 1.0])]
        )
        assert await adapter.count(ws, "kb1") == 2
        info = await adapter.describe(ws, "kb1")
        assert info is not None and info.count == 2

    async def test_drop_removes_the_collection_and_is_idempotent(self) -> None:
        adapter, ws = self._lifecycle(), self._workspace()
        await adapter.create(ws, "kb1", 2, "cosine")
        await adapter.upsert(ws, "kb1", [self._chunk("c1", [1.0, 0.0])])
        await adapter.drop(ws, "kb1")
        assert await adapter.describe(ws, "kb1") is None
        assert await adapter.count(ws, "kb1") == 0
        assert await adapter.dense_search(ws, "kb1", [1.0, 0.0], 5) == []
        await adapter.drop(ws, "kb1")  # a missing collection is a no-op
        # Dropped, it can be created again at another width.
        await adapter.create(ws, "kb1", 3, "cosine")
        info = await adapter.describe(ws, "kb1")
        assert info is not None and info.dim == 3

    async def test_generations_are_separate_collections(self) -> None:
        """An index key in the `kb_id` slot is a collection of its own: the
        building generation of a rebuild does not see the active one's chunks,
        and dropping one leaves the other answering."""
        adapter, ws = self._lifecycle(), self._workspace()
        await adapter.create(ws, "kb1", 2, "cosine")
        await adapter.create(ws, "kb1-g1", 3, "cosine")
        await adapter.upsert(ws, "kb1", [self._chunk("old", [1.0, 0.0])])
        await adapter.upsert(ws, "kb1-g1", [self._chunk("new", [1.0, 0.0, 0.0])])

        old = await adapter.dense_search(ws, "kb1", [1.0, 0.0], 5)
        new = await adapter.dense_search(ws, "kb1-g1", [1.0, 0.0, 0.0], 5)
        assert [hit.chunk.id for hit in old] == ["old"]
        assert [hit.chunk.id for hit in new] == ["new"]

        await adapter.drop(ws, "kb1")
        new = await adapter.dense_search(ws, "kb1-g1", [1.0, 0.0, 0.0], 5)
        assert [hit.chunk.id for hit in new] == ["new"]

    async def test_lifecycle_cannot_cross_a_tenant_boundary(self) -> None:
        adapter, ws_a, ws_b = self._lifecycle(), self._workspace(), self._workspace()
        await adapter.create(ws_a, "kb1", 2, "cosine")
        await adapter.upsert(ws_a, "kb1", [self._chunk("c1", [1.0, 0.0])])
        assert await adapter.describe(ws_b, "kb1") is None
        assert await adapter.count(ws_b, "kb1") == 0
        await adapter.drop(ws_b, "kb1")
        assert await adapter.count(ws_a, "kb1") == 1

    @pytest.mark.parametrize("metric", DISTANCE_METRICS)
    async def test_the_metric_is_honoured(self, metric: str) -> None:
        """`near` is closest by distance, `far` points the same way and is
        longer: cosine and dot rank `far` first, l2 ranks `near` first. Scores
        are higher-is-better whatever the metric."""
        adapter, ws = self._lifecycle(), self._workspace()
        await adapter.create(ws, "kb1", 2, metric)
        info = await adapter.describe(ws, "kb1")
        assert info is not None and info.metric in (None, metric)
        await adapter.upsert(
            ws, "kb1", [self._chunk("far", [2.0, 0.0]), self._chunk("near", [0.9, 0.1])]
        )
        hits = await adapter.dense_search(ws, "kb1", [1.0, 0.0], 2, metric=metric)
        expected = ["near", "far"] if metric == "l2" else ["far", "near"]
        assert [hit.chunk.id for hit in hits] == expected
        assert hits[0].score >= hits[1].score


class EmbeddingProviderContract:
    """Conformance for `tamtree.embedding_providers` (D-G7)."""

    def make_provider(self) -> EmbeddingProvider:
        raise NotImplementedError("override make_provider()")

    def sample_texts(self) -> list[str]:
        return ["green tea brewing guide", "black coffee roasting notes"]

    def is_deterministic(self) -> bool:
        """Override to `False` for a provider whose output varies per call."""
        return True

    async def test_declares_name_and_dim(self) -> None:
        provider = self.make_provider()
        assert isinstance(provider, EmbeddingProvider)
        assert isinstance(provider.name, str) and provider.name
        assert isinstance(provider.dim, int) and provider.dim > 0

    async def test_returns_one_vector_per_input_in_order(self) -> None:
        provider = self.make_provider()
        texts = self.sample_texts()
        vectors = await provider.embed(texts)
        assert len(vectors) == len(texts)

    async def test_every_vector_has_the_declared_width(self) -> None:
        """`dim` is what sizes the per-width pgvector index; a provider whose
        output disagrees with it would silently fall off that index."""
        provider = self.make_provider()
        vectors = await provider.embed(self.sample_texts())
        assert all(len(vector) == provider.dim for vector in vectors)
        assert all(isinstance(value, float) for vector in vectors for value in vector)

    async def test_empty_input_returns_empty(self) -> None:
        provider = self.make_provider()
        assert await provider.embed([]) == []

    async def test_is_deterministic_for_a_fixed_input(self) -> None:
        if not self.is_deterministic():
            pytest.skip("provider declares itself non-deterministic")
        provider = self.make_provider()
        texts = self.sample_texts()
        assert await provider.embed(texts) == await provider.embed(texts)


class RerankerContract:
    """Conformance for `tamtree.rerankers` (D-G7)."""

    def make_reranker(self) -> Reranker:
        raise NotImplementedError("override make_reranker()")

    def make_candidates(self) -> list[ScoredChunk]:
        return [
            ScoredChunk(
                chunk=Chunk(
                    id=f"c{i}",
                    document_id="doc1",
                    ord=i,
                    text=text,
                    embedding=None,
                ),
                score=1.0 - i / 10,
            )
            for i, text in enumerate(
                ["green tea brewing guide", "black coffee roasting notes", "oolong steeping times"]
            )
        ]

    def query(self) -> str:
        return "how do I brew green tea"

    async def _rerank(self, *, top_n: int = 2) -> tuple[list[ScoredChunk], list[ScoredChunk]]:
        reranker = self.make_reranker()
        candidates = self.make_candidates()
        result = await reranker.rerank(
            "ws_a", self.query(), list(candidates), top_n=top_n, profile=None
        )
        return candidates, result

    async def test_declares_name(self) -> None:
        reranker = self.make_reranker()
        assert isinstance(reranker, Reranker)
        assert isinstance(reranker.name, str) and reranker.name

    async def test_result_is_capped_at_top_n(self) -> None:
        """The caller sizes its context window on `top_n` — returning more is
        not a generous reranker, it is an overflowed prompt."""
        _, result = await self._rerank(top_n=2)
        assert len(result) <= 2

    async def test_invents_no_candidate(self) -> None:
        candidates, result = await self._rerank()
        allowed = {c.chunk.id for c in candidates}
        assert {c.chunk.id for c in result} <= allowed
        assert len({c.chunk.id for c in result}) == len(result)

    async def test_scores_are_non_increasing(self) -> None:
        _, result = await self._rerank(top_n=3)
        scores = [c.score for c in result]
        assert scores == sorted(scores, reverse=True)

    async def test_empty_candidates_returns_empty(self) -> None:
        reranker = self.make_reranker()
        assert await reranker.rerank("ws_a", self.query(), [], top_n=3, profile=None) == []


class SearchProviderContract:
    """Conformance for `tamtree.search_providers` (crew-essentials CE6).

    Override `make_provider`. A provider that calls out over HTTP also
    overrides `make_http` to return a `SafeHttpClient` whose wire is a recorded
    transport answering `query()`, so the suite never reaches the network."""

    def make_provider(self) -> SearchProvider:
        raise NotImplementedError("override make_provider()")

    def make_credential(self) -> dict[str, str]:
        return {"api_key": "contract-test-key"}

    def make_http(self) -> SafeHttpClient:
        return SafeHttpClient()

    def query(self) -> str:
        return "how do I brew green tea"

    async def _search(self, k: int) -> list[SearchResult]:
        provider = self.make_provider()
        async with self.make_http() as http:
            return await provider.search(
                self.query(), k, credential=self.make_credential(), http=http
            )

    async def test_declares_name_and_credential_type(self) -> None:
        provider = self.make_provider()
        assert isinstance(provider, SearchProvider)
        assert isinstance(provider.name, str) and provider.name
        assert isinstance(provider.display_name, str) and provider.display_name
        assert isinstance(provider.credential_type, str) and provider.credential_type

    async def test_results_are_capped_at_k(self) -> None:
        """`k` is what the model asked for and what its context is sized on."""
        assert len(await self._search(2)) <= 2

    async def test_results_are_absolute_web_urls(self) -> None:
        for result in await self._search(3):
            assert isinstance(result, SearchResult)
            assert result.url.startswith(("http://", "https://")), result.url
            assert result.title


#: What `FunctionProviderContract.make_connection` must be able to stage. Each is
#: one recorded exchange (a `RecordingTransport` for an HTTP provider, a stubbed
#: client for a cloud SDK): the contract says *what* the far side answers, the
#: author records *how* their cloud says it.
FunctionScenario = Literal[
    "list",  # one or more pages of functions, ending with no cursor
    "ok",  # a sync call that succeeds
    "function_error",  # the function ran and failed
    "throttled",  # the platform refused for rate
    "untrusted",  # auth or trust failed
    "accepted",  # an async invoke was accepted (callback-capable providers)
    "poll",  # 202 + status URL, one "running" status, then done (polling providers)
]


class FunctionProviderContract:
    """Conformance for `tamtree.function_providers` (§17.13).

    Override `make_provider()` and `make_connection(scenario)`. When
    `make_connection` returns a `FakeFunctionConnection`, request counting works
    out of the box; a provider built on a cloud SDK rather than `conn.http()`
    overrides `network_calls()` to count its stubbed calls instead.
    """

    def make_provider(self) -> FunctionProvider:
        raise NotImplementedError("override make_provider()")

    def make_connection(self, scenario: FunctionScenario) -> FunctionConnection:
        raise NotImplementedError("override make_connection(scenario)")

    def function_ref(self) -> FunctionRef:
        return FunctionRef(name="tamtree-echo")

    def network_calls(self, conn: FunctionConnection) -> int:
        if isinstance(conn, FakeFunctionConnection):
            return len(conn.requests)
        raise NotImplementedError(
            "override network_calls(conn) when make_connection does not return a "
            "FakeFunctionConnection"
        )

    def _call(
        self, wait: WaitMode = "result", body: bytes = b'{"v": 1, "items": []}'
    ) -> Invocation:
        return Invocation(body=body, idempotency_key="idem-1", wait=wait, timeout_s=30)

    async def _invoke(
        self, scenario: FunctionScenario, wait: WaitMode = "result"
    ) -> FunctionReply | Accepted | PollHandle:
        provider = self.make_provider()
        return await provider.invoke(
            self.make_connection(scenario), self.function_ref(), self._call(wait)
        )

    async def test_declares_name_credential_types_and_consistent_limits(self) -> None:
        provider = self.make_provider()
        assert isinstance(provider, FunctionProvider)
        assert isinstance(provider.name, str) and provider.name
        assert provider.credential_types, "declare the connection types this provider accepts"
        limits = provider.limits()
        assert limits.sync_max_s <= SYNC_CEILING_S
        assert "result" in limits.wait_modes
        if limits.async_request_max_bytes is not None:
            assert "callback" in limits.wait_modes

    async def test_list_functions_pages_to_the_end(self) -> None:
        """Pages terminate and never repeat. One page is fine — an HTTPS
        connection *is* one function — but a cursor must lead somewhere new."""
        provider = self.make_provider()
        conn = self.make_connection("list")
        names: list[str] = []
        cursor: str | None = None
        for _ in range(10):
            page = await provider.list_functions(conn, region=None, cursor=cursor)
            names.extend(f.ref.name for f in page.functions)
            cursor = page.next_cursor
            if cursor is None:
                break
        else:
            raise AssertionError("list_functions never returned a last page")
        assert names, "the 'list' scenario stages at least one function"
        assert len(names) == len(set(names)), "a cursor must not repeat an earlier page"

    async def test_sync_invoke_returns_the_reply(self) -> None:
        reply = await self._invoke("ok")
        assert isinstance(reply, FunctionReply)
        assert reply.status == "ok"
        assert reply.body

    async def test_a_function_error_is_a_reply_not_an_exception(self) -> None:
        """The call ran and was billed; its logs are the user's only explanation."""
        reply = await self._invoke("function_error")
        assert isinstance(reply, FunctionReply)
        assert reply.status == "function_error"
        assert reply.function_error

    async def test_throttling_raises_throttled(self) -> None:
        with pytest.raises(FunctionThrottled):
            await self._invoke("throttled")

    async def test_a_trust_failure_names_what_is_missing(self) -> None:
        with pytest.raises(FunctionTrustError) as refused:
            await self._invoke("untrusted")
        assert refused.value.missing

    async def test_an_oversize_request_is_refused_before_the_network(self) -> None:
        provider = self.make_provider()
        conn = self.make_connection("ok")
        body = b"x" * (provider.limits().request_max_bytes + 1)
        with pytest.raises(FunctionRequestTooLarge):
            await provider.invoke(conn, self.function_ref(), self._call(body=body))
        assert self.network_calls(conn) == 0

    async def test_a_callback_invoke_is_accepted_not_answered(self) -> None:
        if "callback" not in self.make_provider().limits().wait_modes:
            pytest.skip("provider does not declare the callback wait mode")
        result = await self._invoke("accepted", wait="callback")
        assert isinstance(result, Accepted | PollHandle)

    async def test_polling_reaches_done(self) -> None:
        provider = self.make_provider()
        if "polling" not in provider.limits().wait_modes:
            pytest.skip("provider does not declare the polling wait mode")
        conn = self.make_connection("poll")
        handle = await provider.invoke(conn, self.function_ref(), self._call("polling"))
        assert isinstance(handle, PollHandle)
        for _ in range(5):
            status = await provider.poll(conn, handle)
            if status.done:
                assert status.reply is not None
                return
        raise AssertionError("the 'poll' scenario never reached done")

    async def test_never_builds_its_own_http_client(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """All HTTP goes through `conn.http()`, so the SSRF/egress policy applies.
        The connection's client is warmed first; any *other* client is refused."""
        provider = self.make_provider()
        conn = self.make_connection("ok")
        if isinstance(conn, FakeFunctionConnection) and conn.has_transport:
            conn.http()

        def refuse(*args: object, **kwargs: object) -> None:
            raise AssertionError("provider built its own httpx client; use conn.http()")

        monkeypatch.setattr(httpx.AsyncClient, "__init__", refuse)
        monkeypatch.setattr(httpx.Client, "__init__", refuse)
        await provider.invoke(conn, self.function_ref(), self._call())


class NodeContract:
    def make_node(self) -> Node:
        raise NotImplementedError("override make_node()")

    def make_context(self) -> ExecutionContext:
        return FakeExecutionContext(inputs={"main": [Item.model_validate({"json": {"a": 1}})]})

    def make_suspending_kit(self, kind: Literal["callback", "poll"]) -> "NodeTestKit | None":
        """§17.13: a `NodeTestKit` whose `run_until_suspended()` makes this node
        suspend with a `kind` wait, and whose mocked responses also cover one
        `poll()` for a poll wait. Required for each kind the node can finish —
        `callback` when it implements `resume`, `poll` when it implements
        `poll`. A node that implements neither leaves this as is."""
        return None

    def resume_event(self) -> ResumeEvent:
        """The callback `resume` is handed in the suspension test. Override
        when an empty JSON object is not something this node's callers send."""
        return ResumeEvent(
            body=b"{}", content_type="application/json", received_at=datetime.now(UTC)
        )

    def test_manifest_is_valid(self) -> None:
        node = self.make_node()
        assert isinstance(node, Node)
        assert isinstance(node.manifest, NodeManifest)

    def test_resume_and_poll_are_coroutines(self) -> None:
        """The engine awaits both; a synchronous one fails every resumed step."""
        node = self.make_node()
        for name, has in (("resume", can_resume(node)), ("poll", can_poll(node))):
            if has:
                assert inspect.iscoroutinefunction(getattr(node, name)), f"{name} must be async"

    @pytest.mark.parametrize("kind", ["callback", "poll"])
    async def test_a_suspending_node_finishes_what_it_started(
        self, kind: Literal["callback", "poll"]
    ) -> None:
        """§5.1: for each wait the node can finish, suspend it through the kit,
        then resume or poll it with the state it left, and check what comes
        back is on the node's declared ports."""
        node = self.make_node()
        if not (can_resume(node) if kind == "callback" else can_poll(node)):
            pytest.skip(f"node implements no {'resume' if kind == 'callback' else 'poll'}()")
        kit = self.make_suspending_kit(kind)
        assert kit is not None, f"override make_suspending_kit() to exercise the {kind} path"
        suspended = await kit.run_until_suspended()
        assert suspended.how.kind == kind
        # The state rides the token row (≤ 64 KiB) as JSON, so it must be both.
        assert len(json.dumps(suspended.state).encode()) <= STATE_MAX_BYTES
        kit.state(suspended.state)
        if kind == "callback":
            output = await kit.resume(self.resume_event())
        else:
            outcome = await kit.poll()
            assert isinstance(outcome, PollOutcome)
            output = outcome.output or {}
        declared = {port.name for port in node.manifest.outputs}
        assert set(output) <= declared
        for items in output.values():
            assert all(isinstance(item, Item) for item in items)

    async def test_execute_returns_declared_ports(self) -> None:
        node = self.make_node()
        output = await node.execute(self.make_context())
        declared = {port.name for port in node.manifest.outputs}
        assert set(output) <= declared
        for items in output.values():
            assert all(isinstance(item, Item) for item in items)

    def test_context_carries_run_variables(self) -> None:
        """§6.7: every context a node runs against answers `variables()` and
        takes `set_variable`, so a node reads or writes run state without
        asking which implementation it was handed. The write is buffered, not
        applied — reading it back inside the same step must not find it."""
        ctx = self.make_context()
        assert isinstance(ctx.variables(), dict)
        ctx.set_variable("_contract_probe", 1)
        assert "_contract_probe" not in ctx.variables()


class CredentialSetupProviderContract:
    """Conformance for `tamtree.credential_setup` (§7 credential setup).

    Override `make_provider()` and `make_context()`; `steps()` lists the
    `(step_id, choice)` pairs your provider serves, and every one is rendered.
    A `FakeSetupContext` is the usual context. `secret_values()` names values
    that must never come back — by default none, because a provider is never
    handed a secret; override it if your context double carries one on purpose.
    """

    def make_provider(self) -> CredentialSetupProvider:
        raise NotImplementedError("override make_provider()")

    def make_context(self) -> SetupContext:
        raise NotImplementedError("override make_context()")

    def steps(self) -> list[tuple[str, str | None]]:
        raise NotImplementedError("override steps() with the (step_id, choice) pairs you serve")

    def secret_values(self) -> list[str]:
        return []

    def test_declares_name_and_credential_types(self) -> None:
        provider = self.make_provider()
        assert isinstance(provider, CredentialSetupProvider)
        assert isinstance(provider.name, str) and provider.name
        assert provider.credential_types, "a provider serves at least one credential type"
        assert all(isinstance(name, str) and name for name in provider.credential_types)

    async def test_every_step_renders_valid_blocks(self) -> None:
        provider = self.make_provider()
        adapter: TypeAdapter[list[SetupBlock]] = TypeAdapter(list[SetupBlock])
        for step_id, choice in self.steps():
            blocks = await provider.render(self.make_context(), step_id, choice)
            # Round-trip through JSON, which is the only way blocks leave the host.
            assert adapter.validate_json(adapter.dump_json(blocks)) == blocks, step_id

    async def test_never_returns_a_secret(self) -> None:
        provider = self.make_provider()
        adapter: TypeAdapter[list[SetupBlock]] = TypeAdapter(list[SetupBlock])
        for step_id, choice in self.steps():
            dumped = adapter.dump_json(await provider.render(self.make_context(), step_id, choice))
            for secret in self.secret_values():
                assert secret.encode() not in dumped, f"{step_id}: a secret value was rendered"

    async def test_an_unknown_step_renders_nothing(self) -> None:
        provider = self.make_provider()
        assert await provider.render(self.make_context(), "no-such-step", None) == []

    async def test_rendering_is_repeatable(self) -> None:
        provider = self.make_provider()
        for step_id, choice in self.steps():
            first = await provider.render(self.make_context(), step_id, choice)
            assert await provider.render(self.make_context(), step_id, choice) == first, step_id


# -- record sources (2.10.0) -----------------------------------------------------


class RecordSourceContract:
    """Conformance for `tamtree.record_sources` (sheet-records).

    Override `make_source()`. Every test starts from an empty list at
    `make_location()` and adds its rows through `append`, so the suite needs
    nothing staged; a source over a real API overrides `make_context()` to hand
    it a context whose HTTP is recorded, and `make_location()` to name the list
    the recording is of.
    """

    ROWS: ClassVar[list[dict[str, Any]]] = [
        {"Title": "Coffee", "Status": "TODO", "Order": 2},
        {"Title": "Tea", "Status": "DONE", "Order": 1},
        {"Title": "Cocoa", "Status": "TODO", "Order": 1},
    ]

    def make_source(self) -> RecordSource:
        raise NotImplementedError("override make_source()")

    def make_context(self) -> ExecutionContext:
        return FakeExecutionContext()

    def make_location(self) -> dict[str, Any]:
        return {"table": "contract"}

    async def _seeded(self) -> tuple[RecordSource, ExecutionContext, dict[str, Any]]:
        source, ctx, location = self.make_source(), self.make_context(), self.make_location()
        for row in self.ROWS:
            await source.append(ctx, location, row)
        return source, ctx, location

    @staticmethod
    def _todo(**extra: Any) -> RecordQuery:
        return RecordQuery(filters=[RecordFilter(column="Status", value="TODO")], **extra)

    async def test_declares_name_and_credential_types(self) -> None:
        source = self.make_source()
        assert isinstance(source, RecordSource)
        assert isinstance(source.name, str) and source.name
        assert isinstance(source.credential_types, tuple)

    async def test_schema_lists_the_columns(self) -> None:
        source, ctx, location = await self._seeded()
        schema = await source.schema(ctx, location)
        assert {"Title", "Status", "Order"} <= {column.name for column in schema.columns}
        assert schema.fingerprint, "a fingerprint is how a step notices renamed columns"

    async def test_find_filters_sorts_and_limits(self) -> None:
        source, ctx, location = await self._seeded()
        ordered = self._todo(sort=[RecordSort(column="Order")])
        found = await source.find(ctx, location, ordered)
        assert [r.fields["Title"] for r in found] == ["Cocoa", "Coffee"]
        first = await source.find(ctx, location, ordered.model_copy(update={"limit": 1}))
        assert [r.fields["Title"] for r in first] == ["Cocoa"]

    async def test_no_match_is_an_empty_list_not_an_error(self) -> None:
        source, ctx, location = await self._seeded()
        none = RecordQuery(filters=[RecordFilter(column="Status", value="ARCHIVED")])
        assert await source.find(ctx, location, none) == []

    async def test_update_writes_only_the_named_fields(self) -> None:
        source, ctx, location = await self._seeded()
        (coffee,) = await source.find(ctx, location, self._todo(limit=1))
        updated = await source.update(ctx, coffee.ref, {"Status": "DONE"})
        assert updated.fields["Status"] == "DONE"
        assert updated.fields["Title"] == coffee.fields["Title"]

    async def test_a_stale_expectation_is_a_conflict(self) -> None:
        """How claiming knows another run got there first."""
        source, ctx, location = await self._seeded()
        (record,) = await source.find(ctx, location, self._todo(limit=1))
        await source.update(ctx, record.ref, {"Status": "In progress"})
        with pytest.raises(RecordConflict):
            await source.update(ctx, record.ref, {"Status": "x"}, expect={"Status": "TODO"})

    async def test_the_marker_round_trips_and_stays_out_of_the_fields(self) -> None:
        source, ctx, location = await self._seeded()
        (record,) = await source.find(ctx, location, self._todo(limit=1))
        claim = RecordMarker(claimed_by="run_contract", claimed_at=datetime.now(UTC))
        marked = await source.update(ctx, record.ref, {}, marker=claim)
        assert marked.marker.id, "a marked record always has an id"
        held = await source.find(ctx, location, RecordQuery(claimed_by="run_contract"))
        assert [r.fields["Title"] for r in held] == [record.fields["Title"]]
        assert set(held[0].fields) <= {"Title", "Status", "Order"}

    async def test_a_marked_record_is_found_again_by_its_ref(self) -> None:
        source, ctx, location = await self._seeded()
        (record,) = await source.find(ctx, location, self._todo(limit=1))
        await source.update(ctx, record.ref, {}, marker=RecordMarker(claimed_by="run_a"))
        (held,) = await source.find(ctx, location, RecordQuery(claimed_by="run_a"))
        assert held.ref.id == held.marker.id
        again = await source.update(ctx, held.ref, {"Status": "DONE"})
        assert again.fields["Title"] == record.fields["Title"]

    async def test_a_key_column_identifies_the_record(self) -> None:
        source, ctx, location = await self._seeded()
        (tea,) = await source.find(
            ctx,
            location,
            RecordQuery(filters=[RecordFilter(column="Title", value="Tea")]),
            key_column="Title",
        )
        assert (tea.ref.key_column, tea.ref.id) == ("Title", "Tea")
        assert (await source.update(ctx, tea.ref, {"Order": 9})).fields["Title"] == "Tea"

    async def test_a_ref_to_nothing_is_not_found(self) -> None:
        source, ctx, location = await self._seeded()
        missing = RecordRef(source=source.name, location=location, id="nope", key_column="Title")
        with pytest.raises(RecordNotFound):
            await source.update(ctx, missing, {"Status": "DONE"})


# -- knowledge providers (2.14.0) ------------------------------------------------


class KnowledgeProviderContract:
    """Conformance for `tamtree.knowledge_providers` (knowledge-plugins, ADR D1).

    Override `make_provider()`. Every test seeds its documents through `seed()`,
    which defaults to `ingest` and so works for any provider declaring it. A
    provider that owns its own ingestion (a managed service that syncs from S3)
    overrides `seed()` to point at a recorded corpus instead, and
    `make_kb()` to name it.

    The isolation test is the one that matters most: it seeds `ws_a` and searches
    `ws_b` for the same `kb_id`, and anything but an empty result fails.
    """

    DOCS: ClassVar[dict[str, str]] = {
        "tea": "green tea brewing guide: steep at eighty degrees",
        "coffee": "black coffee roasting notes for a dark espresso",
        "cocoa": "cocoa from bean to bar, and why tea is not involved",
    }

    def make_provider(self) -> KnowledgeProvider:
        raise NotImplementedError("override make_provider()")

    def make_kb(self) -> str:
        return "kb_contract"

    async def seed(
        self, provider: KnowledgeProvider, workspace_id: str, kb_id: str, docs: dict[str, str]
    ) -> None:
        if not isinstance(provider, Ingestable):
            raise NotImplementedError(
                "this provider does not ingest; override seed() to stage its corpus"
            )
        outcomes = await provider.ingest(
            workspace_id,
            kb_id,
            [
                IngestDocument(
                    document_id=doc_id, title=doc_id, mime_type="text/plain", content=text.encode()
                )
                for doc_id, text in docs.items()
            ],
        )
        assert [o.error for o in outcomes if o.error] == []

    async def _seeded(self) -> tuple[KnowledgeProvider, str]:
        provider, kb = self.make_provider(), self.make_kb()
        await self.seed(provider, "ws_a", kb, self.DOCS)
        return provider, kb

    async def test_declares_name_and_capabilities(self) -> None:
        provider = self.make_provider()
        assert isinstance(provider, KnowledgeProvider)
        assert isinstance(provider.name, str) and provider.name
        assert isinstance(provider.capabilities, ProviderCapabilities)

    async def test_declared_capabilities_match_the_implemented_protocols(self) -> None:
        """A capability Studio offers must be one the provider can perform."""
        provider = self.make_provider()
        assert provider.capabilities.ingest == isinstance(provider, Ingestable)
        assert provider.capabilities.sync == isinstance(provider, Syncable)

    async def test_search_finds_a_seeded_document(self) -> None:
        provider, kb = await self._seeded()
        payload = await provider.search(
            RetrievalRequest(workspace_id="ws_a", kb_id=kb, query="espresso roasting", k=3)
        )
        assert payload.chunks and payload.chunks[0].document_id == "coffee"
        assert payload.chunks[0].text, "a hit carries its text; the run record shows it"

    async def test_search_returns_at_most_k(self) -> None:
        provider, kb = await self._seeded()
        payload = await provider.search(
            RetrievalRequest(workspace_id="ws_a", kb_id=kb, query="tea coffee cocoa", k=1)
        )
        assert len(payload.chunks) <= 1

    async def test_chunk_ids_are_the_chunks_in_order(self) -> None:
        """The groundedness judge and the run record both read `chunk_ids`."""
        provider, kb = await self._seeded()
        payload = await provider.search(
            RetrievalRequest(workspace_id="ws_a", kb_id=kb, query="tea", k=3)
        )
        assert payload.chunk_ids == [chunk.id for chunk in payload.chunks]

    async def test_an_empty_kb_is_an_empty_result_not_an_error(self) -> None:
        provider = self.make_provider()
        payload = await provider.search(
            RetrievalRequest(workspace_id="ws_a", kb_id="kb_empty", query="tea", k=3)
        )
        assert payload.chunks == [] and payload.chunk_ids == []

    async def test_tenant_isolation_is_unbypassable(self) -> None:
        provider, kb = await self._seeded()
        payload = await provider.search(
            RetrievalRequest(workspace_id="ws_b", kb_id=kb, query="green tea", k=3)
        )
        assert payload.chunks == []

    async def test_delete_removes_a_document(self) -> None:
        provider, kb = await self._seeded()
        if not isinstance(provider, Deletable):
            pytest.skip("provider does not implement Deletable")
        await provider.delete("ws_a", kb, ["coffee"])
        payload = await provider.search(
            RetrievalRequest(workspace_id="ws_a", kb_id=kb, query="espresso roasting", k=3)
        )
        assert all(chunk.document_id != "coffee" for chunk in payload.chunks)

    async def test_health_reports_without_searching(self) -> None:
        provider = self.make_provider()
        if not isinstance(provider, HealthCheckable):
            pytest.skip("provider does not implement HealthCheckable")
        assert isinstance(await provider.health(), ProviderHealth)


# -- ingest and query stages (2.14.0, ADR D2) ---------------------------------------


class DocumentParserContract:
    """Conformance for `tamtree.document_parsers`. Override `make_parser()`, and
    `sample()` with a document in one of the mime types the parser declares."""

    def make_parser(self) -> DocumentParser:
        raise NotImplementedError("override make_parser()")

    def make_context(self) -> PipelineContext:
        return FakePipelineContext()

    def sample(self) -> tuple[bytes, str, str]:
        """`(data, mime_type, filename)` with at least one sentence of text."""
        return b"A first paragraph of text.\n\nA second one.", "text/plain", "sample.txt"

    async def test_declares_name_and_mime_types(self) -> None:
        parser = self.make_parser()
        assert isinstance(parser, DocumentParser)
        assert isinstance(parser.name, str) and parser.name
        assert parser.mime_types and all("/" in mime for mime in parser.mime_types)

    async def test_parses_its_sample_into_blocks_with_text(self) -> None:
        data, mime, filename = self.sample()
        blocks = await self.make_parser().parse(data, mime, filename, self.make_context())
        assert blocks and all(isinstance(block, Block) for block in blocks)
        assert any(block.text.strip() for block in blocks)

    async def test_an_empty_document_is_no_blocks_not_an_error(self) -> None:
        _data, mime, filename = self.sample()
        assert await self.make_parser().parse(b"", mime, filename, self.make_context()) == []


class ChunkerContract:
    """Conformance for `tamtree.chunkers`. Override `make_chunker()`."""

    BLOCKS: ClassVar[list[Block]] = [
        Block(text="Introduction", kind="heading", headings_path=["Guide"]),
        Block(
            text=" ".join(f"Sentence number {i} explains a detail." for i in range(60)),
            headings_path=["Guide", "Details"],
        ),
    ]

    def make_chunker(self) -> Chunker:
        raise NotImplementedError("override make_chunker()")

    def make_config(self) -> ChunkerConfig:
        return ChunkerConfig(target_tokens=120, overlap_pct=10, mime_type="text/markdown")

    async def test_declares_a_name(self) -> None:
        chunker = self.make_chunker()
        assert isinstance(chunker, Chunker)
        assert isinstance(chunker.name, str) and chunker.name

    async def test_chunks_blocks_into_drafts_that_cover_the_text(self) -> None:
        drafts = await self.make_chunker().chunk(list(self.BLOCKS), self.make_config())
        assert drafts and all(isinstance(draft, ChunkDraft) for draft in drafts)
        assert all(draft.text.strip() for draft in drafts)
        joined = " ".join(draft.text for draft in drafts)
        assert "Sentence number 0" in joined and "Sentence number 59" in joined

    async def test_no_blocks_is_no_chunks(self) -> None:
        assert await self.make_chunker().chunk([], self.make_config()) == []


class ChunkEnricherContract:
    """Conformance for `tamtree.chunk_enrichers`. Override `make_enricher()`,
    and `params()` if it needs any to do something."""

    CHUNKS: ClassVar[list[ChunkDraft]] = [
        ChunkDraft(text="The refund window is 30 days.", metadata={"page": 1}),
        ChunkDraft(text="Contact support@example.com for help.", metadata={"page": 2}),
    ]

    def make_enricher(self) -> ChunkEnricher:
        raise NotImplementedError("override make_enricher()")

    def make_context(self) -> PipelineContext:
        return FakePipelineContext()

    def params(self) -> dict[str, Any]:
        return {}

    def document(self) -> DocumentInfo:
        return DocumentInfo(document_id="doc1", title="Policy", uri="policy.md")

    async def _enriched(self) -> list[ChunkDraft]:
        return await self.make_enricher().enrich(
            self.document(), list(self.CHUNKS), self.make_context(), self.params()
        )

    async def test_declares_a_name(self) -> None:
        enricher = self.make_enricher()
        assert isinstance(enricher, ChunkEnricher)
        assert isinstance(enricher.name, str) and enricher.name

    async def test_every_chunk_that_came_in_comes_out_in_order(self) -> None:
        """Synthetic chunks may be added; the source chunks are never dropped
        or reordered — they are what the document says."""
        out = await self._enriched()
        assert all(isinstance(draft, ChunkDraft) for draft in out)
        sources = [draft for draft in out if not draft.is_synthetic]
        assert len(sources) == len(self.CHUNKS)
        assert [d.metadata.get("page") for d in sources] == [1, 2]

    async def test_the_input_is_not_mutated(self) -> None:
        before = list(self.CHUNKS)
        chunks = list(self.CHUNKS)
        await self.make_enricher().enrich(
            self.document(), chunks, self.make_context(), self.params()
        )
        assert chunks == before


class QueryTransformContract:
    """Conformance for `tamtree.query_transforms`. Override `make_transform()`."""

    def make_transform(self) -> QueryTransform:
        raise NotImplementedError("override make_transform()")

    def make_context(self) -> PipelineContext:
        return FakePipelineContext()

    def params(self) -> dict[str, Any]:
        return {}

    async def test_declares_a_name(self) -> None:
        transform = self.make_transform()
        assert isinstance(transform, QueryTransform)
        assert isinstance(transform.name, str) and transform.name

    async def test_returns_at_least_one_query_to_run(self) -> None:
        variants = await self.make_transform().transform(
            "what is the refund window?", [], self.make_context(), self.params()
        )
        assert variants and all(isinstance(v, QueryVariant) for v in variants)
        assert all(v.text.strip() for v in variants)
        assert all(v.weight > 0 for v in variants)


def check_store_probe(result: object) -> StoreProbe:
    """The conformance check for a vector store's connection probe (2.16.0).

    Call it with what `probe()` returned against a real, reachable store:
    the result must validate as a `StoreProbe`, say it is ok, and have done
    the whole round trip — a probe that only reached the store has not shown
    a knowledge base can live there. Returns the parsed result for any
    store-specific assertions."""
    probe = StoreProbe.model_validate(result)
    assert probe.ok, f"probe failed against a reachable store: {probe.detail}"
    assert probe.reachable, "an ok probe must have reached the store"
    assert probe.round_trip is True, "an ok probe must have written, searched and deleted"
    assert probe.metrics, "a probe names the distance metrics the store supports"
    assert set(probe.metrics) <= set(DISTANCE_METRICS), probe.metrics
    assert probe.max_dims is None or probe.max_dims > 0
    return probe


class AttachableCollectionsContract:
    """`AttachableCollections` conformance (2.18.0, ADR D3 attached collections).

    Subclass it and override `make_adapter` and `make_foreign_collection`, which
    creates a collection the way some other tool would: under a name of its own,
    with a payload shape of its own. Nothing in the suite may write to it.
    """

    #: The foreign collection's points: id, vector, payload.
    POINTS: ClassVar[list[tuple[str, list[float], dict[str, Any]]]] = [
        (
            "p1",
            [1.0, 0.0],
            {"body": "Refunds take five days.", "page_title": "Refunds", "lang": "en"},
        ),
        ("p2", [0.0, 1.0], {"body": "Shipping is free.", "page_title": "Shipping", "lang": "de"}),
        ("p3", [0.7, 0.7], {"page_title": "No text here", "lang": "en"}),
    ]
    MAPPING = AttachedMapping(text_field="body", title_field="page_title", metadata_fields=["lang"])

    def make_adapter(self) -> VectorStoreAdapter:
        raise NotImplementedError("override make_adapter()")

    async def make_foreign_collection(
        self, name: str, dim: int, points: list[tuple[str, list[float], dict[str, Any]]]
    ) -> None:
        raise NotImplementedError("override make_foreign_collection()")

    async def _attached(self) -> tuple[Any, str]:
        import uuid

        adapter = self.make_adapter()
        assert isinstance(adapter, AttachableCollections), "adapter is not AttachableCollections"
        name = f"foreign-{uuid.uuid4().hex[:10]}"
        await self.make_foreign_collection(name, 2, self.POINTS)
        return adapter, name

    async def test_describes_a_foreign_collection_and_lists_it(self) -> None:
        adapter, name = await self._attached()
        info = await adapter.describe_collection("ws-any", name)
        assert info is not None
        assert info.dim == 2 and info.count == 3
        assert {"body", "page_title", "lang"} <= set(info.fields)
        assert name in await adapter.list_collections("ws-any")
        assert await adapter.describe_collection("ws-any", f"{name}-missing") is None

    async def test_does_not_list_its_own_collections(self) -> None:
        """A collection the adapter made for a managed knowledge base is not
        offered for attaching: it would be read twice, and the attach would
        not follow a rebuild."""
        import uuid

        adapter, foreign = await self._attached()
        before = await adapter.list_collections("ws-any")
        await adapter.ensure_collection(str(uuid.uuid4()), str(uuid.uuid4()), 2)
        after = await adapter.list_collections("ws-any")
        assert foreign in after
        # Names are the adapter's own (some are digests), so the check is that
        # making a managed collection adds nothing to what can be attached.
        assert after == before, sorted(set(after) - set(before))

    async def test_search_reads_points_through_the_mapping(self) -> None:
        adapter, name = await self._attached()
        hits = await adapter.search_attached("ws-any", name, [1.0, 0.0], 5, self.MAPPING)
        # Nearest first; a point with no text is skipped, never returned blank.
        # Compared by content: a store may require its own point-id format.
        assert [hit.chunk.metadata.get("title") for hit in hits] == ["Refunds", "Shipping"]
        assert all(hit.chunk.text for hit in hits)
        top = hits[0].chunk
        assert top.text == "Refunds take five days."
        assert top.document_id == top.id  # no id_field: the point's own id
        assert top.metadata.get("title") == "Refunds"
        assert top.metadata.get("lang") == "en"
        assert "body" not in top.metadata  # unmapped fields stay out

    async def test_search_honours_k_and_mapped_filters(self) -> None:
        adapter, name = await self._attached()
        assert len(await adapter.search_attached("ws-any", name, [1.0, 0.0], 1, self.MAPPING)) == 1
        german = await adapter.search_attached(
            "ws-any", name, [1.0, 0.0], 5, self.MAPPING, filters={"lang": "de"}
        )
        assert [hit.chunk.metadata.get("title") for hit in german] == ["Shipping"]

    async def test_reading_writes_nothing(self) -> None:
        adapter, name = await self._attached()
        await adapter.search_attached("ws-any", name, [0.0, 1.0], 5, self.MAPPING)
        info = await adapter.describe_collection("ws-any", name)
        assert info is not None and info.count == 3
