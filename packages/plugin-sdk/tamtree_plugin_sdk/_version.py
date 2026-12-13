"""Contract semver — the version plugins compile against (§17.8, §20.3)."""

from typing import Final

# 1.1.0 (P14 Phase 1): additive — `ExecutionContext.assets` + the `AssetStore`
# seam (§17.3).
# 1.2.0 (P14 T6): additive — `ToolResult.binary`, the `BinaryPutter` handle,
# and `ToolRuntime.execute`'s `binary_store` param (§17.6). Backward-compatible,
# so plugins pinned to `^1.0` still load.
# 1.3.0 (P14 T7): additive — the bidirectional `BinaryStore` handle (extends
# `BinaryPutter` with `get_binary`) for code-node binary materialization
# (§17.6). Backward-compatible; the `ToolRuntime.execute` signature is
# unchanged, so `^1.x` pins still load.
# 1.4.0 (P14 T7b): additive — `ToolSpec.kind` gains `"curated"`, the first-party
# curated-CLI tool family (ffmpeg Media node and future image-gen etc.) executed
# behind `CuratedCliToolRuntime`. A new enum member is backward-compatible for
# existing plugins (they never emit it); `^1.x` pins still load.
# 1.5.0 (DP-G batch 1): additive — the two-tier extension model. `tiers`
# (`ExtensionTier`, `SUPPORTED_TIERS`), `ExtensionManifest` +
# `extension_manifest_of`, `HostServices` / `UsageEntry` / `ObjectStoreHandle`
# reached through the new keyword-only `PluginRegistry(host=…)`, and the
# `database` permission (§17.8, D-G1…D-G3). Every piece is optional with a
# default: an existing `register(registry)` never looks at `registry.host`, an
# implementation that declares no `ExtensionManifest` still registers, and no
# family Protocol gained a member — so `^1.x` pins load unchanged.
# 1.6.0 (DP-G batches 2-3): additive — everything the SDK gained after 1.5.0.
# Batch 2: the declarative runtime and its vocabulary (`HttpOperationSpec` and
# friends, `templating`, `KnowledgeSourceSpec` / `RecordMapping`, the
# `tamtree.credential_types` group and `TemplateSpec.credential_types`).
# Batch 3: the two in-process families `tamtree.embedding_providers` and
# `tamtree.rerankers` — `EmbeddingProvider` / `Reranker` Protocols, their
# contract bases, and `registry.embedding_providers()` / `.rerankers()` (D-G7).
# New groups and new optional surfaces only; no existing Protocol gained a
# member, so `^1.x` pins load unchanged.
# 1.7.0 (DP-G batch 4): additive — the authoring surface caught up with the
# families that already existed. `tamtree_plugin_sdk` re-exports `PluginRegistry`,
# the `GROUP_*` constants, `BinaryPutter`, `CredentialFieldSpec` and
# `CredentialTypeSpec`, which G10's scaffolds and G11's extracted Qdrant plugin
# each turned out to need — an author using the facade could not previously type
# a `register(registry)` parameter, name the group they register into, or author a
# credential-type or tool-runtime plugin at all. Facade additions only: every name
# is the same object `tamtree_sdk` already exported, no Protocol gained a member,
# and the runtime behaviour change in this batch (a refused registration now names
# the missing protocol member) is a message, not a contract. `^1.x` pins load
# unchanged.
# 1.8.0 (DP-H batch 1): additive — versions and declared settings.
# H1: `ExtensionManifest.version` and `KnowledgeSourceSpec.version`, both
# defaulted to 1, so every manifest and spec written before them still validates
# and materializes. H3: `PluginCapabilities.settings` (default empty) with the
# `plugin_settings_prefix` helper, plus `registry.plugin_settings()`.
# Two behaviour changes ride along and are worth naming, because neither is
# reachable by a plugin pinned to `^1.x` that does not opt in: a *declarative*
# extension whose spec content changes without a version bump is now refused
# (D-H1 — it is a data-authoring rule, not a Protocol), and a manifest declaring
# a settings key that is misnamespaced or secret-shaped is refused at parse
# (D-H2 — only reachable by declaring the new field). No Protocol gained a
# member; `^1.x` pins load unchanged.
# 1.9.0 (DP-H batch 2): additive — the declarative inner loop. H5 adds
# `LoadOptionsSpec` and `ParamField.load_options` (default `None`), which is what
# finally lets a third-party extension in *either* tier populate a dropdown from
# the vendor's own API. H4 adds no SDK type; its one contract-visible change is
# that a materialized declarative manifest now reports `supports_probe: true`,
# which widens what the platform offers rather than what a plugin must provide.
# An `options` field can now be satisfied by `load_options` as well as by
# `options` or `load_options_method` — a loosened requirement, so no manifest
# that validated before fails now. `^1.x` pins load unchanged.
# 1.10.0 (DP-H batch 3): additive — declarative nodes on the canvas. H6 adds
# `DeclarativeNodeSpec` / `NodeOutputSpec`, the `DeclarativeExtensionSpec` base
# both declarative spec models now share, the `Node` resource kind, the
# `{item.*}` templating namespace (opt-in through the new `namespaces=` argument,
# so every existing caller keeps exactly the two it had), and `NodeManifest.tier`
# — defaulted to `"code"`, so every manifest ever written still validates, and
# the field is provenance the palette reads rather than behaviour. H7 (`tamtree
# extension eject`) is mostly CLI, but it does widen the authoring facade the way
# 1.7.0 did: `tamtree_plugin_sdk` re-exports `HttpOperationSpec` and
# `SafeHttpClient`, which an ejected package needs to name the spec it embeds and
# the client it executes it through. Both are the same objects `tamtree_sdk`
# already exported. No Protocol gained a member; `^1.x` pins load unchanged.
# 1.11.0 (DP-H batch 5): additive — `LoadedPlugin.distribution` and
# `.distribution_version`, both defaulted to `None`, recording which installed
# distribution each plugin's entry point came from. O2's convergence check
# compares a declared plugin set (pinned pip requirement lines) against what a
# process actually loaded, and only the distribution answers in that vocabulary;
# the manifest name is the plugin's identity, not the thing a requirement pins.
# Read best-effort from `EntryPoint.dist`, so a hand-built registry still loads
# with both fields `None` and every consumer tolerates that. No Protocol gained
# a member; `^1.x` pins load unchanged.
# 1.12.0 (I1, ingest-discovery-contract): additive — `SourceDocument` can now
# describe a document that was *discovered* rather than fetched. `content_ref`
# becomes `str | None` (a widening, so every value that validated before still
# does), and `source_kind` / `source_config` arrive defaulted so a caller that
# names neither gets byte-identical behaviour, the platform's `child` marker
# included. This closes the half of D-G8's M2 that `emit_child` left open: a crawl
# listing a sitemap, a glob walk over a mounted volume and an S3 bucket listing all
# enumerate without reading, and each previously had to choose between downloading
# everything and writing `kb_documents` directly — which a `plugins/*` distribution
# cannot do at all.
# Two refusals are new, and neither is reachable without opting in: a discovered
# child that names no `source_kind` (nothing would ingest it) and a `source_kind`
# the instance does not serve (BC5 — checked against the registry and this
# workspace's declarative sources, never a hardcoded list). One tightening on the
# *consuming* side: `fetch` now rejects a yielded document with no `content_ref`,
# which was previously a `get_bytes(None)` further down the pipeline. `^1.x` pins
# load unchanged.
# 1.13.0 (agent-in-pipeline, Phases 3-4): additive — running a reusable agent as
# a pipeline step. Four surfaces, and the first deserves a caveat rather than the
# usual "no Protocol gained a member".
# `ExecutionContext.run_tool(spec, input) -> ToolResult` (§17.6) — the only path
# a node executes a tool through. This *is* a new Protocol member, but on the
# consumer side: `ExecutionContext` is the object the platform hands *to* a node,
# so plugins call it rather than implement it, and both in-tree implementers (the
# engine's node context and `FakeExecutionContext`) have it. A plugin that
# hand-rolled its own context double instead of using `FakeExecutionContext`
# needs the method to satisfy `isinstance`; nothing else changes for `^1.x`.
# `accepts_binary_store(runtime_type)` moves into `tamtree_sdk.tools` from the
# crew harness, now that both the harness's tool shim and `run_tool` must ask
# before passing the 1.2.0 `binary_store` kwarg. Same function, public home.
# `NodeConfigurationError` (subclasses `ValueError`, so no existing handler
# changes) — a node declaring itself unrunnable as configured, which the engine
# surfaces as a **non-retryable** step failure. It exists because `packages/ai`
# may not import temporalio (§20.2) and so cannot express non-retryability
# itself; a misconfigured step burning its whole retry budget was the original
# defect this work was opened to fix.
# `ParamType` gains `"crew_reference"`, the Crew step's published-crew picker —
# the same shape of widening as 1.4.0's `ToolSpec.kind += "curated"`, and
# backward-compatible for the same reason: existing plugins never emit it.
# 1.14.0 (workflow-nodes Phase 6): additive — run-scoped workflow variables.
# `FlowDefinition.variables: list[VariableSpec]` defaults to empty, so every
# stored definition still loads and a flow declaring none behaves identically.
# `ExecutionContext.variables()` and `.set_variable(name, value)` are new
# Protocol members, on the same consumer side as 1.13.0's `run_tool`:
# `ExecutionContext` is what the platform hands *to* a node, so plugins call it
# rather than implement it, and both in-tree implementers (the engine's node
# context and `FakeExecutionContext`) have them. A plugin that hand-rolled its
# own context double instead of using `FakeExecutionContext` needs both methods
# to satisfy `isinstance`; nothing else changes for `^1.x`. The expression scope
# gains `$vars`, which widens what an author may write rather than what a plugin
# must provide.
# 1.15.0 (workflow-nodes Phase 3): additive — the trust and knowledge layers
# become reachable from a pipeline, not only from a crew.
# `ExecutionContext.knowledge_search(kb_id, query, ...)` returns ranked chunks
# as plain dicts, and `ExecutionContext.check(detector, text, ...)` runs one
# registered guardrail detector and returns its verdict as a plain dict. Both
# sit on the same consumer side as 1.14.0's `variables()`: `ExecutionContext` is
# what the platform hands *to* a node, so plugins call these rather than
# implement them, and both in-tree implementers (the engine's node context and
# `FakeExecutionContext`) have them. A plugin that hand-rolled its own context
# double instead of using `FakeExecutionContext` needs both methods to satisfy
# `isinstance`; nothing else changes for `^1.x`. Neither is reachable unless the
# worker was booted with a retriever / with detectors installed, so a
# zero-extension kernel is unaffected (I4).
# 1.16.0 (knowledge-rag P1.1): additive — retrieval tuning reaches the adapter
# contract. `rrf_fuse` gains `weights`, `hybrid_search` gains `alpha` / `explain`
# / `metric`, `dense_search` gains `metric`, `ScoredChunk` gains `debug` and
# `AdapterCapabilities` gains `fixed_metric`. Every one is keyword-only with a
# default that reproduces today's behaviour exactly — which is what makes alpha=NULL
# ranking-identical to the unweighted fusion it replaces (D-K1, BC1), since a
# uniform weight only scales the fused scores and so preserves their order.
# The one thing an adapter author must know: core *passes* the new keyword
# arguments, so a `dense_search` / `hybrid_search` that neither names them nor
# accepts `**kwargs` needs its signature widened. It may then ignore them
# entirely and stay conformant — `fixed_metric` exists precisely so a store that
# cannot honour `metric` can say so instead of pretending. Every in-tree adapter
# was updated with this bump. `^1.x` pins load unchanged.
# (Renumbered twice as parallel branches landed ahead of it: authored as "1.13.0"
# while agent-in-pipeline held that number, then moved to 1.16.0 when
# workflow-nodes took 1.14.0 and 1.15.0. Those merges are also where
# `ExecutionContext` ends up carrying four new consumer-side members from three
# branches — `knowledge()` from here, `run_tool` from 1.13.0, `variables()` /
# `set_variable()` from 1.14.0 and `knowledge_search()` / `check()` from 1.15.0 —
# so each entry's caveat about a hand-rolled context double compounds with the
# others.)
# 1.17.0 (knowledge-rag P2.3): additive — `ToolSpec.config: dict[str, Any] = {}`,
# per-attachment configuration a `ToolRuntime` reads at execute time. It exists
# because attaching knowledge bases to an agent has to *scope* what the managed
# `knowledge.search` tool may reach, and the per-call `input` cannot carry that:
# `input` is the model's own argument, so an allowlist living there is an
# allowlist the model can edit. `config` is the binding rather than the argument,
# which is the whole of the distinction.
# Additive in both directions: a spec that omits it gets `{}`, and a runtime that
# ignores it behaves exactly as it does today — which is deliberately what an
# empty allowlist means (a directly attached catalog tool still reaches every
# knowledge base in its workspace). `^1.x` pins load unchanged.
# 1.18.0 (knowledge-rag P5.2): additive — `Retriever.search(rerank=...)` and
# `RetrievalUsed.reranked`, the optional second pass over retrieved chunks.
# Both default to the pre-P5.2 behaviour: `rerank=None` inherits the knowledge
# base's own setting, which is off unless someone configured a rerank profile,
# and `reranked=False` is what every payload said implicitly before.
# The same shape as 1.16.0's adapter widening, and the same caveat: **core
# passes the new keyword argument**, so an out-of-tree `Retriever` must widen
# its `search` signature to accept it (it may then ignore it and stay
# conformant). `runtime_checkable` isinstance checks attribute *presence*, not
# signatures, so nothing stops satisfying the Protocol — the failure would be a
# TypeError at call time, which is why this is a minor bump rather than a
# footnote. The in-tree implementation and the SDK's `FakeRetriever` were both
# updated with it. `^1.x` pins load unchanged.
# 1.19.0 (knowledge-rag P7.1): additive on the source side — `IngestContext`
# gains `warn(message)`, the channel for "I did the work, but not entirely the
# way you asked". `local_volume` needs it (a walk that skips files resolving
# outside the allowed roots must say so, and neither raising nor silence is
# right), and every discovery-shaped source wants it: a bucket listing skipping
# an archived object, a Drive export refusing a format. Messages land on
# `kb_documents.warning`, which P6.2 added for the same purpose one layer up.
# **Additive for sources, mandatory for contexts** — the same asymmetry D-G8
# recorded for the v2 methods, and the honest reading: the Protocol is what a
# source may rely on, so a context that cannot warn no longer satisfies it. The
# server's context and the SDK's `FakeIngestContext` were both updated here; a
# hand-rolled context double needs the method added. Synchronous and non-raising
# by contract, so it is callable mid-walk without an await point. `^1.x` pins
# load unchanged.
# 1.20.0 (knowledge-rag P9.1): additive — the write half of knowledge.
# `ExecutionContext.indexing()` returns an `Indexer`, with `IndexItem` /
# `IndexedItem` / `IndexResult` as its plain-data payloads. Same consumer side
# as 1.13.0's `run_tool` and 1.15.0's `knowledge_search`: `ExecutionContext` is
# what the platform hands *to* a node, so plugins call this rather than
# implement it, and both in-tree implementers (the engine's node context and
# `FakeExecutionContext`) have it. A plugin that hand-rolled its own context
# double instead of using `FakeExecutionContext` needs the method to satisfy
# `isinstance` — the fifth entry to say so, and the reason the SDK ships a fake.
# Unreachable unless the worker was booted with an indexer, so a zero-extension
# kernel is unaffected (I4).
# **What the seam deliberately does not offer is the point** (D-K17): it is
# scoped to a knowledge base and has no raw counterpart — no embed step, no
# vector-store address — so a workflow cannot pair a model with a store of its
# own choosing, and what a pipeline writes and a search reads can never disagree
# about the vector space. `^1.x` pins load unchanged.
# 1.21.0 (knowledge-rag P10.2): additive — following a knowledge graph.
# `ChunkFetchable` is a new **optional** adapter capability (`get_chunks`), the
# third of its kind after `NeighborSearchable` and `ConnectionConfigurable` and
# for the same structural reason: `VectorStoreAdapter` is `runtime_checkable`
# and the registry refuses anything failing it, so a member added *there*
# rejects every installed adapter at boot. Graph traversal ends holding chunk
# *ids* — the edges are core Postgres rows — and none of the three search
# methods can express "fetch these", because there is no query and no ranking.
# An adapter without it degrades to no graph expansion, exactly as one without
# `NeighborSearchable` degrades to no surrounding context.
# `Retriever.search` gains keyword-only `graph_expand`; `RetrievedChunk` gains
# `via` / `via_entity` and `RetrievalUsed` gains `graph_expanded` — all
# defaulted, so a retriever double written before this still satisfies the
# Protocol structurally and a node reading neither field is unaffected. A bump
# rather than a footnote for the reason 1.18.0 gives: a *caller* passing the new
# keyword to an older hand-rolled double is a TypeError at call time. The
# in-tree implementations and the SDK's `FakeRetriever` were both updated.
# `^1.x` pins load unchanged.
# 1.22.0 (knowledge-rag, §20.1 repair): additive — `kb_config`, the knowledge
# base's config vocabularies (`CHUNK_STRATEGIES`, `PREP_MODES`,
# `DEFAULT_CRAWL_PAGES` / `MAX_CRAWL_PAGES`). No new behaviour and no new
# values: these are the same tuples `tamtree_nodes.chunking` and
# `tamtree_nodes.prep` already exported, moved to the one package both the API
# and the plugin may import. They had to move because the API names them to
# build its DTO patterns, and a module-level `from tamtree_nodes import ...` on
# the `create_app` path breaks the §20.1 kernel-only boot outright — which is
# exactly what `make kernel-smoke` caught. `tamtree_nodes` re-exports every
# name under its old spelling, so no plugin import changes. A bump for the
# reason 1.7.0 was one: new importable surface, even where the objects are not
# new. `^1.x` pins load unchanged.
# 1.23.0 (workflow-nodes, loop-body picker): additive — `ParamType` gains
# `"loop_body_reference"`, the Loop node's published-pipeline picker for
# `flow_id`. Same shape of widening as 1.13.0's `"crew_reference"` and
# backward-compatible for the same reason: existing plugins never emit it.
# 1.24.0 (skills-enhancements T1, D-SK4): additive — `SkillDocument` gains
# `source_commit`, the upstream revision a fetched skill was read at. Optional
# and defaulted, so a `SkillSource` that never sets it satisfies the Protocol
# unchanged and the importer records the same "imported before update tracking"
# state it records for every skill that predates `skill_source_refs`. A field on
# a plain-data payload rather than a Protocol member, so no hand-rolled double
# needs updating; the `git` source fills it from `rev-parse HEAD` and treats a
# failure to read one as non-fatal. `^1.x` pins load unchanged.
# 1.25.0 (skills-private-repos T3): additive — a new `tamtree_sdk.git_auth`
# module. `git_auth_env` builds the `GIT_CONFIG_*` triple that authenticates an
# https git remote from a basic-auth credential, with the origin-scoping,
# host-allowlist (`credential_host_allowed`, CP-PR1 finding 1) and auth-failure
# helpers around it, plus `url_carries_userinfo` (T5/D-PR4) — the rule that a
# repository URL may not carry the secret itself, which both the API and the
# `git` source enforce. The `SkillSource` Protocol is untouched: a
# source still takes a plain dict and the server still resolves and injects, so
# nothing a plugin implements moves. The bump is for the reason 1.7.0's was —
# new importable surface. It lives in the SDK rather than beside either caller
# because both need it and neither may import the other (§20.2 rule 3), and
# because two copies of the URL-scoping rule would be two chances to get wrong
# the one thing it exists to get right. `^1.x` pins load unchanged.
# 1.26.0 (workflow-v3 phase 3, T3.1/T3.2): additive — a new `tamtree_sdk.contract`
# module (the output-contract vocabulary: `SchemaProvenance`, `infer_schema`,
# `merge_schemas`, `contract_fields`, `detect_drift`), and `PortSpec.output_schema`,
# the *declared* provenance of what a port carries. Both optional: a manifest that
# declares nothing validates exactly as before and its contract is filled in from
# the last run instead, so every node ever written is unchanged. It lives in the
# SDK rather than beside the API for 1.25.0's reason — the node manifest, the
# engine and the server all read the same shape, and a second copy of the
# inference rules would be a second answer to "is this field required?", which is
# the one thing the module exists to answer once. `^1.x` pins load unchanged.
# 1.27.0 (workflow-v3 phase 3, T3.21b): additive — `ContractField.description`,
# carried through from the schema's own JSON Schema `description`. The field
# defaults to `None`, so every producer written against 1.26.0 constructs the
# model unchanged and every consumer that ignores it reads what it always did.
# It is here rather than computed in the frontend because the flattening that
# produces a row already has the schema node in hand, and a second walk to pick
# up one string would be a second place for the path rules to drift.
# 1.28.0 (connector-pool, OAuth batch 3): additive — `CredentialFieldSpec.default`,
# applied by the server on create when the submitted field is blank. Defaults to
# `None`, so a spec written against 1.27.0 fills nothing in and every existing
# credential type behaves exactly as before. It exists because `placeholder` is
# only greyed-out text: a type whose authorize/token URLs are fixed by the vendor
# (LinkedIn, Google) had no way to answer for them, so every author retyped two
# URLs exactly or found out at connect time. Create-only and never overwriting a
# supplied value, so it cannot silently change a stored credential. `^1.x` pins
# load unchanged.
# 1.29.0 (model-collections, phase C): the `model_tier` node param changes type
# from `options` to `string` — its value is now any model-collection slug the
# workspace has, and a static workspace-agnostic manifest cannot enumerate those.
# Minor rather than major because it is additive for readers: the value was
# always a string on the wire, every previously valid value (`""`, `fast`,
# `balanced`, `deep`) is still valid, and the frontend has rendered this param
# from its own picker since P6.6 rather than from the manifest's options array —
# so the removed list had no reader. `^1.x` pins load unchanged.
# 1.30.0 (model-collections, phase E): additive — `ModelProfileOut.collection_ids`,
# with the matching optional field on create and update. A profile can say which
# model collections it belongs to, so "add this model to Fast" is answerable from
# the model form instead of only from the collection's page. Additive for
# readers (a new list field, always present) and optional for writers: absent on
# update means "leave membership alone", never "clear it", so a client written
# against 1.29.0 that PUTs a rename does not empty the profile's collections.
# Membership only — *order*, and therefore which model a collection tries first,
# stays writable exclusively through `PUT /api/model-collections/{id}/members`.
# `^1.x` pins load unchanged.
# 1.31.0 (loop-item-status, phases B+C): additive — `tamtree.loop` gains a third
# output port, `status`, and a new node type `tamtree.return` gains a `_return`
# envelope on its items. Additive for readers: `main` and `failed` keep their
# exact meaning and shape, so every saved loop flow and every expression written
# against one behaves as before; a reader that does not know `status` simply
# never connects it. The Return envelope is read by the loop and sub-workflow
# collectors, which fall back to the previous "last node with a non-empty main"
# rule whenever a body carries no Return — with one correction that is a
# behaviour change rather than an addition: the Sub-workflow Trigger is no
# longer a candidate for that fallback, so a body whose steps all emitted
# nothing now returns nothing instead of the pass's own input echoed back as
# though it were output. `^1.x` pins load unchanged.
# 1.32.0 (agent-step autonomy): behaviour change on `ExecutionContext.run_tool`
# — a `side_effecting` ToolSpec is no longer refused outright. It executes when
# the spec carries `allow_autonomous` (SEC-F3/§6.8's per-tool, audit-logged
# opt-out from the approval gate, already on `ToolSpec` and already honored by
# the crew harness); without the flag it is refused exactly as before, because a
# pipeline step still has no §6.8 seam to park on. No signature changed and no
# field was added, so a node written against 1.31.0 compiles and runs unchanged
# — but it may now be handed a side-effecting tool where the seam previously
# guaranteed it could not be, which is why this is recorded rather than silent.
# The engine also now mints the §17.6 idempotency key for such calls
# (`{run_id}:{node_id}:{ordinal}:{input digest}`) instead of passing None, so an
# activity retry dedups an identical call rather than acting twice. `^1.x` pins
# load unchanged.
# 1.33.0 (tool advertisement): additive — `ToolSpec.description` and
# `ToolSpec.input_schema`, plus `advertised_description()` /
# `advertised_input_schema()` which derive what the model is shown from them.
# Both fields default empty and the accessors then return exactly the pre-1.33
# advertisement (`"Execute the {id} tool."` and an open `input` object), so a
# plugin that constructs a `ToolSpec` positionally or omits them is unaffected
# and `^1.x` pins load unchanged.
# Why it was needed: the catalog has synced every MCP tool's description and
# JSON Schema since the servers feature shipped, but nothing carried them from
# the `tools` row to the model. Every agent — crew and pipeline step alike — was
# offered `input: object` with no fields named, so any tool with required
# arguments was uncallable in practice: the model guessed, the server rejected
# the call on validation, and the agent gave up. The resolver now projects both
# columns on the agent-version *and* the crew-member path, so the same tool is
# advertised identically wherever it is attached.
# 1.34.0 (bounded download): additive — `tamtree_sdk.http_client.get_bounded`,
# a new importable surface, `ResponseTooLargeError` promoted to the package
# root and to `tamtree_plugin_sdk` (a caller that can raise the cap has to
# be able to catch it hitting one), plus an optional keyword-only
# `max_response_bytes` on `SafeHttpClient.request` that overrides the size
# cap for one call. Nothing else is relaxed: the scheme allowlist, egress
# allowlist, DNS pinning, private-range denial, SNI and per-hop redirect
# re-validation all live in `_pin_request`, which is untouched and still
# runs on every hop. No signature lost a parameter and no default changed,
# so a plugin written against 1.33.0 compiles and behaves identically, and
# `^1.x` pins load unchanged.
#
# Why it was needed: a client is built once per node context with one
# `max_response_bytes`, and the constructor is the only place that value
# can be set — `ExecutionContext.http()` builds it with `block_private` and
# `egress_allowlist` alone. A node whose whole job is fetching one large
# artifact from a URL that expires shortly (a generated video) therefore
# had two options: raise the cap for every request the node ever makes, or
# reach around `SafeHttpClient` with raw httpx — and the second is exactly
# the hole SEC-C1 exists to close. `max_bytes` is required on `get_bounded`
# and has no default, so no caller raises the cap by accident.
## 1.35.0 (video-generation V3.2): additive — the curated-tool contract becomes
# reachable from outside the monorepo. A new `tamtree_sdk.curated` module holds
# `CuratedBackend` / `Preset` and their payloads (`MediaLimits`, `PresetOutput`,
# `CompiledCommand`, `CuratedCompileError`), all six re-exported from the
# package root and from `tamtree_plugin_sdk`; and a new entry-point group
# `tamtree.curated_backends` (kind `curated_backend`) registers one, with
# `registry.curated_backends()` to read them back.
#
# Why it was needed: D11 already asserted that `CuratedBackend`/`Preset` were
# "structural Protocols registered into a shared registry", and none of that was
# true — the three names lived in `packages/nodes`, the plugin SDK exported no
# curated symbol, and no group existed. A plugin adding a curated tool had to
# import `tamtree_nodes.curated` directly, coupling a published distribution to
# an unversioned internal module. The objects themselves are not new and the
# in-tree ffmpeg backend is unchanged; `tamtree_nodes.curated` re-exports every
# moved name under its old spelling, so no existing import changes.
#
# What deliberately did **not** move is the point of the split:
# `CuratedCliToolRuntime`, the SEC-D3 hosted gate and the SEC-D1 sandbox stay
# server-side. The group contributes a *backend* — a binary path, a preset
# vocabulary and a fixed argv — never a runtime, so a plugin cannot reach
# isolation internals or weaken them. No Protocol gained a member and no
# signature changed; `^1.x` pins load unchanged.

## 1.36.0 (video-generation V3.2): additive — `MediaLimits` gains
# `limit_address_space: bool = True`, and `CuratedCliToolRuntime` passes it to
# `run_sandboxed`. Existing backends are unaffected by construction: the
# default is the behaviour they already had, and the field is keyword-optional
# on a frozen dataclass, so every current `MediaLimits(...)` call still
# type-checks and still gets `RLIMIT_AS`.
#
# Why it was needed: `RLIMIT_AS` caps *virtual* address space, and a browser
# reserves an enormous amount of it at startup — measured ~6 TB of VmSize
# against ~890 MB of RSS. The V0.3 spike drove the shipped `run_sandboxed`
# with the exact parameters `CuratedCliToolRuntime` passes today and the child
# was dead in 0.2s, inside Node's own startup, before any tool code ran:
# `WebAssembly.instantiate(): Out of memory`. `run_sandboxed` has had the
# `limit_address_space=False` escape hatch since T2.1 and documents it for
# precisely this case — but the curated runtime never passed it, so a curated
# backend could not reach it. This closes that gap and nothing else.
#
# The asymmetry is deliberate: it is a **backend**-declared property, not a
# node param and not a `ToolLimits` field. Whether a tool's memory use is
# measurable by address space is a fact about the tool, and a workspace author
# must not be able to switch off a resource control. A backend that declines it
# owes a replacement ceiling and the docstring says so.

#
# ── Merge note (2026-09-27, S6 of the SDK separation) ─────────────────────────
# `main` and the external-runtime branch both numbered their changes from 1.31.0
# while apart, so 1.32.0 to 1.36.0 meant two different things. On merge, `main`'s
# entries above kept their numbers and the branch's below moved up by five:
# its 1.32.0 to 1.40.0 are now 1.37.0 to 1.45.0. The `tamtree-sdk 1.40.0` once
# rehearsed on TestPyPI (deleted 2026-09-27) is this file's 1.45.0. Planning notes
# written on the branch before this date use the old numbers.
# 1.37.0 (external-runtime batch 1, D16): additive — a new `tamtree_sdk.sandbox`
# module. The SEC-D1 primitives (`run_sandboxed`, `sandbox_env`,
# `safe_workdir_path`, `SandboxResult`, `PayloadTooLarge`, `UnsafeWorkdirPath`,
# `netns_isolation_available`, `MAX_PAYLOAD_BYTES`, `DEFAULT_FSIZE_BYTES`) move
# here unchanged from `tamtree_nodes.sandbox` — same code, same behaviour, both
# in-tree callers (`code.py`, `curated.py`) repointed. The bump is for 1.25.0's
# and 1.22.0's reason: new importable surface, even where the objects are not
# new.
# It moves because the App Runtime agent (D16) ships from `tamtree-runtime`, a
# different repo, and applies these controls inside the workspace pod. It gets
# them by installing this wheel — which is what keeps "the isolation logic is
# not forked" true across a repo boundary, as a pinned dependency rather than a
# promise. Stdlib-only, so `packages/sdk` gained no dependency and the §20.1
# kernel boot is unaffected.
# Unlike 1.22.0's `kb_config`, no re-export is left behind under the old
# spelling: `tamtree_nodes.sandbox` was never plugin-facing vocabulary, it is
# the SEC-D1 machinery itself, and a second importable name for the security
# boundary is the one thing this move exists to prevent. An out-of-tree importer
# (there is no known one) updates the import path. `^1.x` pins load unchanged.
# 1.38.0 (external-runtime batch 1, D16): additive — `ToolSpec.kind` gains
# `"app"`, a published versioned App executed in the workspace's own runtime pod
# through `GrpcWorkspaceRuntime`, and `tamtree_sdk.workspace_runtime` is the new
# module holding that driver. The kind is the same widening as 1.4.0's
# `"curated"` and backward-compatible for the same reason: existing plugins
# never emit it.
# The driver's dependencies (`grpcio`, `tamtree-runtime-proto`) are an optional
# extra imported lazily, so a zero-extension kernel boots with neither installed
# — importing `tamtree_sdk` does not import grpc, and selecting this driver
# without the extra fails with a message that names it. The App *node* is batch
# 6; the kind lands here early because a driver branch no ToolSpec can reach is
# dead code, and dead code is not testable. `^1.x` pins load unchanged.
# 1.39.0 (external-runtime batch 6, D16): additive — `tamtree_sdk.workspace_runtime`
# names its three configuration refusals (`CLIENT_NOT_INSTALLED`,
# `NO_WORKSPACE_RUNTIME`, `NO_APP_RUNTIME_CONFIGURED`) and exports
# `is_runtime_configuration_refusal()` so a node can tell "this deployment cannot
# run this step" from "this step ran and failed". The first is non-retryable and
# an operator's to fix, so it is now raised as `NodeConfigurationError` and
# reaches the caller verbatim rather than as a `platform.unexpected` error ref;
# the second is unchanged. Constants and one predicate only — no Protocol gained
# a member, and a driver that ignores all four behaves exactly as before, so
# `^1.x` pins load unchanged.
# 1.40.0 (external-runtime batch 7, D16): additive — `tamtree_sdk.sandbox`
# gains `SandboxSetupError`, raised when a SEC-D1 control could not be applied
# and the command therefore never ran. It exists because the controls moved out
# of a `preexec_fn` and into a post-exec shim (`_sandbox_shim`, private), which
# is a change of mechanism rather than of behaviour: the same controls, in the
# same order, on the same process the command becomes.
# The mechanism had to change because `preexec_fn` is what makes CPython
# `fork()` instead of `vfork()`, and a `fork()` runs every `pthread_atfork`
# handler the process has registered — gRPC's among them, in a child holding
# copies of locks nobody will unlock. In the App Runtime agent that aborted the
# sandbox child at a measured ~4 % of Code steps; the engine worker holds the
# same channels through `GrpcWorkspaceRuntime`, so it had the same window.
# Callers see two differences, both narrowing: a failure to drop privileges is
# now `SandboxSetupError` rather than an opaque `SubprocessError`, and it can
# no longer be confused with the code exiting non-zero. Everything else — the
# rlimits, the netns, the workdir, the caps, the exit codes, `FileNotFoundError`
# for a command that does not exist — is unchanged. `^1.x` pins load unchanged.
# 1.41.0 (external-runtime batch 8, D16): `EndpointResolver.resolve()` takes the
# tool `kind` being dispatched (`resolve(workspace_id, *, kind="code")`), and
# `GrpcWorkspaceRuntime` passes it. Widening a Protocol method, so it is not
# purely additive: an out-of-tree resolver (there is no known one) must accept
# the keyword — `StaticEndpointResolver` and the control plane's own
# `PostgresEndpointResolver` are updated here, and `EndpointResolver` is
# `runtime_checkable` by name only, so an old implementation fails at the call
# rather than at the isinstance.
# It exists because the answer to "where does this workspace execute" now
# depends on what is being executed. SEC-D3's isolation floor gates the
# `code_node` entitlement; a deployment whose operator has declared its cluster
# single-tenant (`TAMTREE_APP_RUNTIME_RUNTIME_CLASS=""`) runs its runtime and
# App pods with no kernel-isolating runtimeClass, and there a published App —
# admin-deployed, scanned, digest-pinned, in a pod installed from the very same
# setting as the workspace runtime beside it — may run where a pasted snippet
# may not. Which kinds the floor gates is the control plane's policy, so the
# kind travels to the resolver rather than the policy travelling to the driver.
# `^1.x` pins load unchanged.
# 1.42.0 (external-runtime batch 8, D16): additive — `APP_WAKE_BUDGET_S` and
# `GrpcWorkspaceRuntime(wake_budget_s=…)`. An App step's client deadline is
# widened by the budget so the *agent* can wait out a pod that is not serving
# yet; a Code step's is unchanged. D-RT10 (a) gives a pinned App version a
# Deployment of its own, so the first call after a publish arrives mid-rollout,
# and `retry_on_fail` is off by default — that was a failed run for a pod that
# was seconds from ready. The waiting belongs to the agent because it is the
# only process with a route to that pod; the grant belongs here because the
# deadline does. Keyword-only with a default, and no Protocol gained a member,
# so `^1.x` pins load unchanged.
# 1.43.0 (external-runtime batch 9, D16): `ExecutionContext.report_logs(lines)`
# — the seam that carries a step's captured stdout out of the worker log and
# onto its `run_steps` row, where the run view can show it to the tenant who
# wrote the code. Not purely additive: it is a new member on a
# `runtime_checkable` Protocol, so an out-of-tree *implementation* of
# `ExecutionContext` must grow it. Consumers are unaffected — a node that never
# calls it behaves identically, and `^1.x` pins load unchanged. In-tree there
# are exactly three implementations (the engine's `_NodeExecutionContext`, the
# SDK's `FakeExecutionContext`, and this Protocol) and all three are updated
# here.
# It exists because a Code step and an App step both captured `print()`,
# returned it with the result, and then dropped it into `ctx.logger` — the
# platform's log, an operator's view. The author of the code had no way to read
# their own output back, which
# `https://docs.tamtree.io/developer-guide/add-capabilities/apps/` said in as many
# words. 1.44.0 (external-runtime batch 10, D16/D-RT9): additive — `tamtree_sdk.
# app_calling`, the App calling convention as code. `render_call` and
# `app_paths` were the App pod agent's, in the proprietary runtime repo; they
# are here because `tamtree app run` has to reproduce a hosted App call exactly
# and lives in this repo, which cannot import that one. Same argument as
# `tamtree_sdk.sandbox` in 1.37.0: a security- or contract-shaped rule with two
# implementations is two implementations that agree until the first fix lands
# in one of them. The agent's `app_exec` is now an adapter over this module,
# and the generated launcher text is unchanged — a byte of drift there is a
# behaviour change for every published App. New module, nothing existing
# altered, so `^1.x` pins load unchanged.
# 1.45.0 (external-runtime, twelfth session): additive — `StepExecutionError`,
# the mirror of `NodeConfigurationError` for a step that *ran* and went wrong,
# plus the `workflow.step_failed` code the engine classifies it as. A node
# raising it gets a retryable step failure whose banner carries `str(error)`
# verbatim instead of `platform.unexpected`'s fixed apology.
# It exists because the run banner told the author "this is not caused by your
# workflow configuration" about a `KeyError` in code they wrote: a code-family
# node signalled "the step ran and failed" with a bare `RuntimeError`, which the
# boundary cannot tell apart from a fault of ours and therefore sanitizes. The
# message survived on the step row and nowhere else. New exception class and a
# new code in an append-only table, nothing existing altered, so `^1.x` pins
# load unchanged — and a node that keeps raising `RuntimeError` keeps exactly
# the behaviour it has today.
#
# ── 2.0.0 (D17 P3, the SDK separation): the first incompatible release ─────────
# The contract moves out of the kernel into its own distribution,
# `tamtree-plugin-sdk`, which now *defines* every plugin-facing name rather than
# re-exporting it, and this file moved with it. `^1.x` pins are refused at boot,
# on purpose: each change below is one a 1.x plugin could trip over.
# - **The entry point receives a `PluginRegistrar`, not the `PluginRegistry`.**
#   A `tamtree.plugins` callable gets `host` and `register(group, name,
#   implementation)`; `register` takes no `plugin=` (the registrar is bound to
#   the plugin's manifest). A plugin that read other families off the registry,
#   or registered under another plugin's name, no longer can (S7).
# - **Application hooks are not plugin contract.** `AuthProvider`,
#   `WorkspaceResolver`, `WorkspaceContext`, `EntitlementGate`, `AuditSink`,
#   `AuditEntry` and `IdempotencyStore` left the plugin surface, and a
#   registrar refuses `register_hook` by name (S7, C3). A third-party audit sink
#   is application code now, not a plugin.
# - **`ExecutionContext.emit_event` is gone** (C1). Run events are the kernel's
#   wire vocabulary; no plugin, example or `tamtree_nodes` node ever emitted
#   one. `FakeExecutionContext` lost `.events` with it.
# - **The contract dialect split from the engine's use of it** (C5):
#   `validate_schema`/`SCHEMA_TYPES` stay public; inference and drift detection
#   (`infer_schema`, `detect_drift`, `ContractField`, …) are kernel.
# - `accepts_binary_store` (a caller's helper) and the `AssetStore` contract
#   base are kernel; `ToolRuntime` and everything in its signature stay public
#   (C2, C3). The curated-backend contract (`CuratedBackend`, `Preset`,
#   `MediaLimits`) is public (C6).
# The import path changes for every name: `tamtree_plugin_sdk`, never
# `tamtree_sdk`. `scripts/codemod_sdk_split.py` rewrites a plugin's imports.
#
# 2.1.0 (cloud-functions F1): additive — a new family, `tamtree.function_providers`
# (kind `function_provider`, code only), for calling a function in the user's
# own cloud: the `FunctionProvider` Protocol and what it exchanges
# (`FunctionConnection`, `Invocation`, `FunctionReply`/`Accepted`/`PollHandle`,
# `ProviderLimits`, the `Function*` errors), envelope v1 (`EnvelopeRequest`,
# `EnvelopeResponse`), `registry.function_providers()`, and in `testing`
# `FunctionProviderContract` and `FakeFunctionConnection`. `ExecutionContext`
# gains two members, `function_provider(name)` and `run_mode()` (`"test"` for
# an editor or simulated run) — the 1.15.0 precedent: a plugin's own context
# double adds them to stay `isinstance`-true; the in-tree fakes already have.
# No signature changed, so `^2.0` pins load unchanged.
# Same minor, cloud-functions F2: the step-suspension surface (§17.13,
# `suspension.py`) — `ResumeHandle`, `CallbackWait`/`PollWait`,
# `StepSuspended`, `ResumeEvent`, `PollOutcome`, the optional node methods
# `resume`/`poll` (`ResumableNode`/`PollingNode`, `can_resume`/`can_poll`) —
# and three more `ExecutionContext` members, `prepare_resume`, `suspend` and
# `state`. `NodeTestKit` gains `run_until_suspended`/`resume`/`poll`. Additive in
# the same way: a node that never suspends never touches any of it.
# Also F2.5: `prepare_resume` takes an optional `signing_connection` (the bound
# credential type whose signing secret verifies the callback), and
# `NodeManifest.constraints` (`ParamConstraint`) — stored param combinations a
# node refuses at save. Both default to nothing, so every plugin loads as is.
#
# 2.2.0 (bedrock-aws-role B1.4): additive for readers, optional for writers —
# the 1.30.0 precedent. `ModelProfileCreate`/`ModelProfileUpdate` gain an
# optional `connection_id` (a Bedrock model's shared AWS role connection), and
# `ModelProfileOut` an optional `credential` (`ModelCredentialRef`: id, name,
# type — never its contents). No `/v1` path changed; the schemas reach the
# OpenAPI document and the generated clients as components.
#
# 2.3.0 (credential-setup-steps A): additive. A credential type may declare its
# setup as steps — `CredentialTypeSpec.setup` (`CredentialSetupStep`, the
# `SetupBlock` vocabulary, `SetupChoice`) and `effective_setup()`, which derives
# the steps of a type that declares none. A new family, `tamtree.credential_setup`
# (`CredentialSetupProvider`, `SetupContext`; `CredentialSetupProviderContract`
# and `FakeSetupContext` in `testing`), computes a step's guidance. On `/v1`,
# `CredentialOut` gains an optional `setup_pending`, and two routes are added:
# `GET /credentials/{id}/setup/{step}`, `PATCH /credentials/{id}/data` and
# `GET /credentials/{id}/fields` (what is stored, never a secret). And
# `CredentialFieldSpec.masked`: a non-secret field shown masked once saved. And
# `SetupChoice.field`: the credential field a step's choice is stored in, so
# the step opens on what was last chosen; unset, a choice is not stored. No
# path or field changed meaning, so `^2.0` pins load unchanged.
#
# 2.4.0 (social-publish, TikTok part A): additive — `CredentialTypeSpec` gains
# `client_id_param` (default `"client_id"`), the wire name of the OAuth2 client
# id in the authorize query and token-endpoint form. Every existing type keeps
# the default and sends exactly what it sent before; the schema reaches the
# OpenAPI document and the generated clients as an optional property.
#
# 2.5.0 (social-publish, refresh on refusal): additive — the 1.15.0 precedent.
# `ExecutionContext` gains `refresh_credential(type_, rejected)`: a node whose
# vendor refused the access token asks once for a newer one before telling the
# user to reconnect. A provider may back it with an optional `refresh(...)`
# (`EnvelopeEncryptionProvider` does); without one it returns `None`.
# `FakeExecutionContext`/`NodeTestKit` gain `refreshed_credentials`. A plugin's
# own context double adds the member to stay `isinstance`-true; no signature
# changed, so `^2.0` pins load unchanged.
#
# 2.6.0 (function-asset-handoff, C1; ADR 0010): additive. `BinaryRef` gains an
# optional `source` (`UrlSource` | `S3Source`, keyed on `kind`; an S3 source
# names its connection's `credential_id`, and may name its `credential_type`
# and `region`, else the reader takes them from the connection) and
# `source_sig`: a file that starts outside Tamtree, fetched by `get_binary` the
# first time a step reads it and stored at `storage_key` (run scratch). Only a
# ref whose `source_sig` is `source_signature(...)` over (workspace, ref id,
# canonical source) is read. `canonical_source`, `source_signature`,
# `source_signature_valid` and `binary_source_key` (`BINARY_SOURCE_KEY_ENV`)
# are exported for the code that makes and checks such refs. `EnvelopeBinary`
# gains an optional `s3` (`EnvelopeS3Location`),
# so a function can name a lasting location beside its link. `ExecutionContext`
# gains `binary_url(ref, *, expires_s=900) -> EnvelopeBinary`, a link another
# system can download an attachment from (the 1.15.0/2.5.0 precedent: a context
# double adds the member to stay `isinstance`-true; `FakeExecutionContext` has it). A plugin that
# reads bytes through `get_binary` is unaffected; one that read `storage_key`
# from the store directly, never supported, finds nothing there until a read.
# No field changed meaning, so `^2.0` pins load unchanged.
#
# 2.7.0 (workflow-promote, W1.2/W3.1/W4.1/W4.3; D3): additive, the 1.6.0
# precedent for a portable-format change. `TemplateMeta` gains an optional
# `source` (`TemplateSource`: instance, flow id, version, content sha) stamped
# by flow export, so a re-import can update the flow it created. `ResourceKind`
# gains `EvalSuite` (`EvalSuiteSpec`: gate suites + cases, opt-in at export)
# and `Asset` (`AssetSpec`: a Load Asset file carried as a binary member), and
# `TemplateRequires` gains `apps` (`AppRequirement`: an App step's slug and
# pinned versions, required rather than carried). Every field is optional with
# a default, so every package written before parses unchanged; no Protocol
# changed, so `^2.0` pins load unchanged.
#
# 2.8.0 (function-error-reporting, A3): additive. `StepExecutionError` takes
# keyword-only `retryable` (default `True`) and `code` (default `None`). A node
# that raises it with `retryable=False` fails its step on the first attempt
# rather than spending the retry budget; the run error is still
# `workflow.step_failed`. Raising it with a message only behaves as before.
# B1/B2: `EnvelopeFinding` (`level`, `message`, optional `check`, `path`, `at`)
# and `EnvelopeResponse.findings`, a list read leniently (each entry validated
# on its own, a bad one dropped with a log line). `ExecutionContext` gains
# `report_findings(findings)`, which the engine writes to `run_steps.findings`
# (migration 1792000000) and `/v1` returns as `StepOut.findings`. A plugin's own
# context double adds the member to stay `isinstance`-true (the 1.15.0/2.5.0
# precedent; `FakeExecutionContext` has it). A reply without `findings` reads
# as before, so `^2.0` pins load unchanged.
# C2: `EnvelopeRequest.check_only` (sent only when a step asks for a check) and
# `EnvelopeResponse.checked`, the function's confirmation that it honoured it.
# C3: `EnvelopeDescribeRequest` (`{"v": 1, "describe": true}`) and
# `EnvelopeDescription` (`input_schema`, `output_schema`), both new names.
#
# 2.9.0 (step-workbench 1.4/1.5; D9): additive, one bump for the side-effect
# guard. Numbered after PR #20's 2.7.0 (workflow-export-import) and PR #21's
# 2.8.0 (function-error-reporting), which landed first (O8). `NodeManifest`
# gains `side_effecting`, `supports_dry_run` and
# `safe_when` (the params under which a side-effecting node is safe, HTTP's
# GET/HEAD) with `is_side_effecting(params)`. `ExecutionContext` gains
# `dry_run()` and `report_sent(record)`: the "Sent" record of what a step sent,
# or in a dry run would have sent (the 1.15.0/2.5.0 precedent: a context double
# adds the members to stay `isinstance`-true; `FakeExecutionContext` and
# `NodeTestKit` have them). Every field defaults to today's behaviour, so
# `^2.0` pins load unchanged.
#
# 2.10.0 (sheet-records): additive — a new family, `tamtree.record_sources`
# (kind `record_source`, code only), the list a flow reads from and takes work
# from. `records` holds the `RecordSource` Protocol and what it exchanges
# (`RecordQuery`/`RecordFilter`/`RecordSort`, `Record`/`RecordRef`/
# `RecordMarker`, `RecordSchema`/`RecordColumn`, the `RecordSourceError`
# family) plus `apply_query`, the one filter every source applies.
# `ExecutionContext` gains `record_source(name)` (the 1.15.0/2.5.0 precedent: a
# context double adds it to stay `isinstance`-true; `FakeExecutionContext` and
# `NodeTestKit` have it), and `run_url()`, the run's page in the app (or
# `None`). `testing` gains `InMemoryRecordSource` and
# `RecordSourceContract`. No existing member changed, so `^2.0` pins load
# unchanged.
#
# 2.11.0 (send-plan S3): additive — an optional `describe_target(params)`
# classmethod on a node (`ProgrammaticNode` carries a default returning `None`):
# what a live run of a side-effecting step reaches, shown in the editor's run
# plan and send confirm. The `Node` Protocol is unchanged and the server reads
# the hook with `getattr`, so a node without it loads and plans as before.
# Also (send plan D6), the backstop behind `supports_dry_run`: `SafeHttpClient`
# takes `dry_run` and then refuses any method but GET/HEAD/OPTIONS with
# `DryRunSendError`, unless the call is marked `extensions=AUTH_REQUEST` (a
# credential exchange that changes nothing outside Tamtree). A node that
# honours `ctx.dry_run()` never meets it. `^2.0` pins load unchanged.
#
# 2.12.0 (crew-essentials CE4/CE5): additive — `ToolSpec.untrusted_source`
# (default `False`) marks a tool whose output is outside content; after a
# segment reads it, later side-effecting calls need approval even on a trusted
# channel. The first-party built-in tools (`web_fetch`, `web_search`,
# `http_request`) set it; no existing tool changes. Also (CE6) a new group,
# `tamtree.search_providers`: the `SearchProvider` Protocol (`search.py`, with
# `SearchResult`/`SearchProviderError`), `SearchProviderContract`, and
# `registry.search_providers()`. `^2.0` pins load unchanged.
#
# 2.13.0 (crew step mode S3, O14): additive — `ToolSpec.retry`
# (`"idempotent" | "side_effect"`, default `"side_effect"`) says whether a
# failed call may be made again. Step mode runs each tool call as its own
# activity, retried only when the tool is `idempotent`. The first-party
# read-only built-ins (`web_fetch`, `web_search`, `current_datetime`) set it;
# every other tool keeps one attempt. `^2.0` pins load unchanged.
#
# 2.14.0 (knowledge-plugins A1; ADR D1; written as 2.12.0 on its branch,
# renumbered when it merged after crew-essentials took 2.12.0 and step mode
# 2.13.0): additive — a new family,
# `tamtree.knowledge_providers` (kind `knowledge_provider`, code only): a knowledge
# base whose storage and retrieval a provider owns. `knowledge_provider` holds the
# `KnowledgeProvider` Protocol (`name`, `capabilities`, `search(RetrievalRequest)`),
# `ProviderCapabilities`, and the optional Protocols asked for with `isinstance`:
# `ProviderConfigurable`, `Ingestable`, `Syncable`, `Deletable`, `HealthCheckable`
# — optional for the reason `NeighborSearchable` is, so no member is ever added to
# the family Protocol itself. `StoreUnavailableError` is the typed, retryable
# answer for an unreachable store (there is no local fallback). In `retrieval`,
# `RetrievedChunk` gains `citation: Citation | None`; `RetrievalUsed` gains
# `stages: list[StageTrace]` and `degraded: list[str]`, and its
# `distance_metric`/`embed_profile`/`vector_store` take `""` defaults, since a
# provider has none of the three. **Removed** (A6, the built-in graph is gone):
# `RetrievedChunk.via`/`via_entity`, `RetrievalUsed.graph_expanded`, and
# `Retriever.search(graph_expand=)`. A removal under a minor bump on purpose:
# knowledge was not live, no plugin in or out of the repo used them, and a
# 3.0.0 would refuse every unrelated `^2.0` plugin at boot for their sake
# (a deliberate break: no backward compatibility for knowledge). Graph
# retrieval is the `graph-lightrag` provider plugin. `testing` gains `KnowledgeProviderContract`
# and `InMemoryKnowledgeProvider`. `vectorstore` gains the optional
# `ChunkIterable` (`iter_chunks`), which `full_context` mode and the eval
# golden-set helper now need since Tamtree keeps no chunk copy (A4).
# `VectorStoreAdapterContract` gains a test that a search returns the text and
# metadata it was upserted with — stricter conformance, not a Protocol change:
# a store that kept only vectors could never have answered a search usefully
# without Tamtree's copy, and now there is none. Every new field defaults to
# today's value and no existing Protocol gained a member, so `^2.0` pins load
# unchanged.
# Also in 2.14.0 (knowledge-plugins C1, ADR D2): four more families for the
# ingest and query stages — `tamtree.document_parsers` (`DocumentParser`),
# `tamtree.chunkers` (`Chunker`), `tamtree.chunk_enrichers` (`ChunkEnricher`) and
# `tamtree.query_transforms` (`QueryTransform`), code only, with `pipeline`'s
# `Block`, `ChunkDraft`, `ChunkerConfig`, `DocumentInfo`, `QueryVariant`,
# `ConversationTurn` and the `PipelineContext` a stage reaches the platform
# through. `testing` gains their four contract kits and `FakePipelineContext`.
# New groups and names only.
# Also in 2.14.0 (C4): `ExtensionManifest` gains three optional fields for
# Studio's catalogue — `use_cases`, `requires_service` (`RequiredService`:
# `docker_profile`, `cloud_docs_url`) and `cost_hint`. Defaulted, so every
# manifest written before them validates unchanged.
# Also in 2.14.0 (D1-D2): federated search. `Retriever.search` and
# `ExecutionContext.knowledge_search` take an optional `kb_ids`, which searches
# several knowledge bases as one ranked list; `RetrievedChunk` gains `kb_id` and
# `RetrievalUsed` gains `kb_ids`. Keyword-only and defaulted, so a single-base
# call is unchanged. A `Retriever` implementation must accept the keyword; the
# server's `EngineRetriever` is the only one outside tests. D5 adds
# `Retriever.search(max_rounds=)` the same way: above 1, a deep search.
# Also in 2.14.0 (E3): `extensions.TextRecallable`, an optional Protocol for a
# `MemoryStore` that owns extraction and embedding (`recall_text`,
# `write_text`). Asked for with `isinstance`; `MemoryStore` is unchanged.
#
# 2.15.0 (security sweep SEC6, S3): additive — `ToolSpec.egress` (default
# `False`) marks a tool whose arguments leave the workspace (a fetch, a search
# query). It is separate from `side_effecting` ("changes state"): a read-only
# tool can still carry data out. After an untrusted read, or on an untrusted
# channel, an egress call parks on approval unless its URL appeared verbatim in
# content the model did not write (URL provenance, decision D2). The first-party
# `web_fetch`, `web_search` and `http_request` set it; every `mcp_external` tool
# is treated as egress whatever it says. `^2.0` pins load unchanged.
#
# 2.16.0 (knowledge indexing 1.0): additive — `vectorstore.CollectionWidthError`
# (a `KnowledgeProviderError`, not retryable). `ensure_collection` may recreate
# an **empty** collection of another width but raises this for a populated one
# instead of dropping it: indexing one document at a new width used to delete
# every other document's vectors. Core purges the KB before a re-index, so a
# deliberate model switch still finds the collection empty. An adapter written
# before 2.16.0 keeps loading; it just keeps its old drop-and-recreate.
# Also in 2.16.0 (knowledge indexing 1.8): `ExecutionContext.resolve_agent`'s
# dict gains `knowledge_bases` (`{id, name, description}` per attached base),
# so the harness can put the knowledge tool back after a crew override replaces
# `tools` or `instructions`. Additive; the baked-in tool and line are unchanged.
# Also in 2.16.0 (knowledge indexing 1.7): `vectorstore.DocumentPrunable`, an
# optional Protocol — `delete_document_except(ws, kb, document_id, keep_ids)` —
# so core can upsert a document's new chunks first and prune the old ones after,
# instead of deleting first. Asked for with `isinstance`; an adapter without it
# keeps delete-then-upsert.
# Also in 2.16.0 (knowledge indexing 3.3): `vectorstore.StoreProbe`, the shape
# of a vector store's connection probe — reachable, authenticated, version, a
# create/write/search/delete round trip on a temporary collection, max dims,
# metrics, keyword (`none`/`filter`/`scored`) and hybrid. `testing.
# check_store_probe` is its conformance check. A probe that returns only
# `{ok, detail}` still validates.
# Also in 2.16.0 (knowledge indexing 3.5a): `ClientCache`, a bounded LRU of
# vendor clients keyed by a hash of the connection, closing an evicted client
# only once no adapter that leased it is alive.
# 2.17.0 (knowledge indexing 2.1, index generations): additive —
# `vectorstore.CollectionLifecycle`, an optional Protocol: `create(ws, key, dim,
# metric)` (idempotent, honours the metric, never drops), `drop`, `count` and
# `describe` → `CollectionInfo`. Core passes an index key in the `kb_id` slot
# (`{kb_id}` for a KB's first generation, `{kb_id}-g{n}` after), so the data
# plane is unchanged. `CollectionMetricError` joins `CollectionWidthError`.
# `ensure_collection` no longer recreates even an empty collection of another
# width; core drops through `CollectionLifecycle` instead. An adapter without
# the Protocol keeps loading; core refuses to rebuild its KBs.
# `testing.CollectionLifecycleContract` is the conformance suite.
# Also in 2.17.0 (knowledge indexing 3.4): `CredentialRequirement.label` and
# `.display_options` (ParamField's shape), so a form shows only the credential
# slot the chosen auth mode uses. Both default to the old behaviour.
# 2.18.0 (knowledge indexing Phase 6, ADR D3 attached collections): additive —
# `AttachableCollections` (`list_collections`, `describe_collection`,
# `search_attached`) and `AttachedScrollable` (`scroll_attached`), optional
# Protocols that read a collection Tamtree did not make, by its own name,
# through an `AttachedMapping`. `CollectionInfo.vectors` (named vectors,
# default empty). `testing.AttachableCollectionsContract` is the conformance
# suite. No existing Protocol gained a member, so `^2.x` pins load unchanged.
CONTRACTS_VERSION: Final = "2.18.0"
