"""The code-tier stub bodies and contract tests `scaffold_extension` renders,
one per family: the text an author's new extension starts from.

Kept apart from the machinery that assembles them (`scaffold_extension`), which
derives each stub's imports from its body. The bodies are templates, not code:
`__CLASS__`, `__NAME__` and `__PKG__` are replaced at render time.
"""

GUARDRAIL_BODY = '''\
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

EVAL_JUDGE_BODY = '''\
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

MEMORY_STORE_BODY = '''\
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

KNOWLEDGE_SOURCE_BODY = '''\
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

SKILL_SOURCE_BODY = '''\
class __CLASS__:
    """A skill source: returns skill documents for a workspace.

    Everything returned enters `scan_status=pending` quarantine — a source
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

VECTOR_STORE_BODY = '''\
class __CLASS__(VectorStoreAdapterBase):
    """A vector-store adapter.

    Extending `VectorStoreAdapterBase` gives you the python-RRF hybrid fallback
    for free — implement `hybrid_search` yourself only if the store does hybrid
    natively, and then say so in `capabilities`. The fallback also applies the
    per-call `alpha` weighting for you, so a store that does not do native
    hybrid gets the lexical/neural tuning without writing any of it.

    This family declares no `name`: the **entry-point name** is the id it
    resolves under, so do not add one.
    """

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
    )

    def __init__(self) -> None:
        self._chunks: dict[tuple[str, str], list[Chunk]] = {}

    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None:
        self._chunks.setdefault((workspace_id, kb_id), [])

    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Chunk]) -> None:
        existing = self._chunks.setdefault((workspace_id, kb_id), [])
        by_id = {chunk.id: chunk for chunk in existing}
        by_id.update({chunk.id: chunk for chunk in chunks})
        self._chunks[(workspace_id, kb_id)] = list(by_id.values())

    async def delete(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        document_id: str | None = None,
        chunk_ids: list[str] | None = None,
    ) -> None:
        kept = [
            chunk
            for chunk in self._chunks.get((workspace_id, kb_id), [])
            if not (document_id is not None and chunk.document_id == document_id)
            and not (chunk_ids is not None and chunk.id in chunk_ids)
        ]
        self._chunks[(workspace_id, kb_id)] = kept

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
        # Replace with a real vector search. Tenant scoping is not optional:
        # the (workspace_id, kb_id) key is what keeps one tenant out of another.
        # `metric` is "cosine" | "dot" | "l2"; honour what the store supports and
        # ignore the rest (declaring `fixed_metric` above if it cannot vary).
        # Whatever the metric, return scores where higher means nearer.
        rows = self._chunks.get((workspace_id, kb_id), [])
        return [ScoredChunk(chunk=chunk, score=1.0) for chunk in rows[:k]]

    async def keyword_search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        k: int,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]:
        rows = [
            chunk
            for chunk in self._chunks.get((workspace_id, kb_id), [])
            if query.lower() in chunk.text.lower()
        ]
        return [ScoredChunk(chunk=chunk, score=1.0) for chunk in rows[:k]]
'''

EMBEDDING_PROVIDER_BODY = '''\
class __CLASS__:
    """An in-process embedding provider.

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

RERANKER_BODY = '''\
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

SEARCH_PROVIDER_BODY = '''\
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

TOOLBOX_IMAGE_BODY = '''\
class __CLASS__Params(BaseModel):
    """Every setting a Run tool step may pass. Anything undeclared is refused,
    so nothing a flow author types reaches the argv unchecked."""

    model_config = ConfigDict(extra="forbid")

    timeout_s: int = Field(default=10, ge=1, le=60)


class __CLASS__:
    """A Toolbox image: a vetted tool a Run tool step runs against the
    workspace's verified Targets.

    Pin `image` by digest (`repo@sha256:...`); a tag is refused at load. Keep
    `command` and `parse` pure: the Toolbox agent builds the argv with
    `command` (the worker never sends one) and reads stdout with `parse`, which
    must skip a line it cannot read rather than raise. Set `intrusive` when the
    tool does more than plain requests; it then runs only on Targets an admin
    marked intrusive.
    """

    name: str = "__NAME__"
    image: str = "registry.example.com/__NAME__@sha256:" + "0" * 64
    license: str = "MIT"
    network: Literal["none", "targets"] = "targets"
    intrusive: bool = False
    limits: ToolboxLimits = ToolboxLimits(timeout_s=300, memory_mb=256)
    params_model: type[BaseModel] = __CLASS__Params

    def command(self, *, params: BaseModel, hosts: Sequence[str]) -> list[str]:
        assert isinstance(params, __CLASS__Params)
        return ["-json", "-timeout", str(params.timeout_s), "-u", ",".join(hosts)]

    def parse(self, stdout: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for line in stdout.splitlines():
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict):
                items.append(data)
        return items
'''

FUNCTION_PROVIDER_BODY = '''\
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

CREDENTIAL_PROVIDER_BODY = '''\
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

TOOL_BODY = '''\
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

NODE_BODY = '''\
class __CLASS__:
    """A node: one step on the canvas.

    Unlike every other family, a node's `manifest` is a **`NodeManifest`**, not
    an `ExtensionManifest` — the palette, the inspector and the compiler all read
    it. The registry narrows on type when it reads an extension manifest, so
    declaring both under one attribute is not possible and not needed.
    """

    # The registry keys a node by `manifest.name`, the type flows refer to.
    # Declare no separate `name`: one that differs refuses the plugin at load.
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
        # One output item per input item, which is the default. A node with
        # no inputs (a trigger) emits a single item instead.
        message = str(ctx.param("message") or "")
        incoming = ctx.input_items() or [Item()]
        return {"main": [Item(json={"message": message}) for _ in incoming]}
'''

CREDENTIAL_TYPE_BODY = """\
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

TELEMETRY_EXPORTER_BODY = '''\
class __CLASS__:
    """A span exporter: where this deployment's traces go.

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

DOCUMENT_PARSER_BODY = '''\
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

CHUNKER_BODY = '''\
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

CHUNK_ENRICHER_BODY = '''\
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

QUERY_TRANSFORM_BODY = '''\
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

KNOWLEDGE_PROVIDER_BODY = """\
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

RECORD_SOURCE_BODY = """\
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

CREDENTIAL_SETUP_BODY = '''\
class __CLASS__:
    """A credential setup provider: what a credential type's setup step shows
    when it has to be computed (credential setup).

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

CREDENTIAL_SETUP_TEST = '''\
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

CURATED_BACKEND_BODY = '''\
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


FUNCTION_PROVIDER_TEST = '''\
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
