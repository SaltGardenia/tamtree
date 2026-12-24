"""Standardized entry-point groups — the complete set; no ad-hoc groups.

Grown deliberately, never ad hoc: the knowledge plugins added the four ingest
and query stage families (parsers, chunkers, enrichers, query transforms), each
with a Protocol and a conformance kit, reversing the "chunking is not
an extension family".
"""

from typing import Final

GROUP_NODES: Final = "tamtree.nodes"
GROUP_TOOLS: Final = "tamtree.tools"
GROUP_GUARDRAILS: Final = "tamtree.guardrails"
GROUP_EVAL_JUDGES: Final = "tamtree.eval_judges"
GROUP_MEMORY_STORES: Final = "tamtree.memory_stores"
GROUP_SKILL_SOURCES: Final = "tamtree.skill_sources"
GROUP_KNOWLEDGE_SOURCES: Final = "tamtree.knowledge_sources"
GROUP_VECTOR_STORES: Final = "tamtree.vector_stores"
# The code tier for embedding and reranking. Both exist for the one case a
# `ModelProfile` over LiteLLM cannot express — **in-process execution** (a bundled
# ONNX model, a local runtime). That distinction is exactly what keeps
# GROUP_MODEL_PROVIDERS reserved below: a chat model is always an endpoint.
GROUP_EMBEDDING_PROVIDERS: Final = "tamtree.embedding_providers"
GROUP_RERANKERS: Final = "tamtree.rerankers"
GROUP_CREDENTIAL_PROVIDERS: Final = "tamtree.credential_providers"
# A curated tool's per-tool half — `CuratedBackend` (binary, presets,
# limits). Unlike every other group here the *runtime* is deliberately not
# extensible through it: isolation, the hosted gate, materialization and
# the sandbox are written once server-side, and a backend contributes
# only the fixed argv it wants run. That asymmetry is the whole point — a
# plugin adds a curated tool without ever reaching sandbox internals.
GROUP_CURATED_BACKENDS: Final = "tamtree.curated_backends"
# Where a run's spans go. Core ships `console` and `otlp` in-tree, and
# OTLP already reaches Langfuse, Grafana Tempo, Jaeger, Datadog and Phoenix —
# so this group is deliberately NOT the "one connector per vendor" seam it
# looks like. It exists for the exporter OTLP cannot express (a proprietary
# wire format, an in-process collector); vendor setups stay documentation.
GROUP_TELEMETRY_EXPORTERS: Final = "tamtree.telemetry_exporters"
# Calling a function in the user's *own* cloud (Lambda, Cloud Run, Azure
# Functions). Code-only, and for the same reason as telemetry exporters: the
# declarative answer for "call my endpoint" is not an extension — it is an
# `https_function` connection on the built-in `https` provider. What remains for
# this group is a cloud's auth protocol plus its control-plane client.
GROUP_FUNCTION_PROVIDERS: Final = "tamtree.function_providers"
# sheet-records: where the Records nodes read and take work from — a spreadsheet
# tab, a table. The nodes own the filter language, claiming and finding a run's
# record again; a source owns only how its rows are read and written, so a new
# provider (Airtable, Excel, a database view) never re-implements claiming.
GROUP_RECORD_SOURCES: Final = "tamtree.record_sources"
# knowledge-plugins: a knowledge base whose storage and retrieval a
# provider owns — a managed RAG service, a graph service, the customer's own
# endpoint. Distinct from GROUP_VECTOR_STORES, where Tamtree ingests and the store
# only holds vectors, and from GROUP_KNOWLEDGE_SOURCES, which is where documents
# come *from*. Core's `http` and `mcp` providers register here.
GROUP_KNOWLEDGE_PROVIDERS: Final = "tamtree.knowledge_providers"
# knowledge-plugins: the ingest and query stages. A KB's pipeline names
# one parser, one chunker and an ordered list of enrichers; a query runs its
# transforms. The engine owns the order — plugins fill stages, never reorder.
GROUP_DOCUMENT_PARSERS: Final = "tamtree.document_parsers"
GROUP_CHUNKERS: Final = "tamtree.chunkers"
GROUP_CHUNK_ENRICHERS: Final = "tamtree.chunk_enrichers"
GROUP_QUERY_TRANSFORMS: Final = "tamtree.query_transforms"
# Unlike every other family this group carries **data, not an implementation**:
# its entry points yield `CredentialTypeSpec` values, so there is no Protocol to
# check and no `_FAMILY_PROTOCOLS` entry. Read it through
# `registry.credential_types()`. A reader expecting a Protocol here is the
# mistake this comment exists to prevent.
GROUP_CREDENTIAL_TYPES: Final = "tamtree.credential_types"
# Credential setup (credential setup steps): what a credential type's
# setup step shows when it must be computed — a CloudFormation quick-create
# link, a CLI command naming this connection's role. The steps themselves are
# data on `CredentialTypeSpec.setup`; this group is only the code that fills a
# step in, and it is handed non-secret fields alone.
GROUP_CREDENTIAL_SETUP: Final = "tamtree.credential_setup"
# The web search behind the built-in `web_search` tool.
# Tavily is core; a self-hoster adds Brave, SearXNG or an internal index here.
GROUP_SEARCH_PROVIDERS: Final = "tamtree.search_providers"
# capability packs B1 (2.17.0): vetted tool images a Run tool step names, run by
# the Toolbox agent behind a per-step egress proxy. See `toolbox.py`.
GROUP_TOOLBOX_IMAGES: Final = "tamtree.toolbox_images"
GROUP_MODEL_PROVIDERS: Final = "tamtree.model_providers"  # RESERVED — not implemented in v1
GROUP_PLUGINS: Final = "tamtree.plugins"  # ee/ hook implementations

ENTRY_POINT_GROUPS: Final[frozenset[str]] = frozenset(
    {
        GROUP_NODES,
        GROUP_TOOLS,
        GROUP_GUARDRAILS,
        GROUP_EVAL_JUDGES,
        GROUP_MEMORY_STORES,
        GROUP_SKILL_SOURCES,
        GROUP_KNOWLEDGE_SOURCES,
        GROUP_VECTOR_STORES,
        GROUP_EMBEDDING_PROVIDERS,
        GROUP_RERANKERS,
        GROUP_CREDENTIAL_PROVIDERS,
        GROUP_CREDENTIAL_TYPES,
        GROUP_CREDENTIAL_SETUP,
        GROUP_CURATED_BACKENDS,
        GROUP_TELEMETRY_EXPORTERS,
        GROUP_FUNCTION_PROVIDERS,
        GROUP_RECORD_SOURCES,
        GROUP_TOOLBOX_IMAGES,
        GROUP_KNOWLEDGE_PROVIDERS,
        GROUP_DOCUMENT_PARSERS,
        GROUP_CHUNKERS,
        GROUP_CHUNK_ENRICHERS,
        GROUP_QUERY_TRANSFORMS,
        GROUP_SEARCH_PROVIDERS,
        GROUP_MODEL_PROVIDERS,
        GROUP_PLUGINS,
    }
)

RESERVED_ENTRY_POINT_GROUPS: Final[frozenset[str]] = frozenset({GROUP_MODEL_PROVIDERS})
