"""Two authoring tiers — which families can be built without writing code.

An extension is always an `ExtensionManifest` plus an implementation. The tiers
differ only in what "implementation" means:

- **declarative** — a spec interpreted by a generic core runtime, shipped as YAML
  inside a template package. Installable at runtime through the existing
  template-import pipeline; no tenant code executes, so it works on a hosted, multi-tenant install.
- **code** — a Python class behind an SDK Protocol, discovered via entry points at
  boot and run in-process. Self-host / verified-image only.

`SUPPORTED_TIERS` is the machine-readable half of the family capability matrix in
`docs/architecture.md`; the prose there carries the "why" column. Keeping
both halves means tooling, the scaffolds and the `/api/extensions` surface can
never disagree with the documented answer.

**No family may be left unstated.** A new entry-point group must add its row here
in the same commit that adds the group — `tests/test_tiers.py` fails otherwise.
Ambiguity about which tier a family supports is what produced the
vendor-integrations-in-core problem this table exists to prevent.

**Nodes carry both tiers in full since.** The declarative half is the `Node`
resource kind: a workspace-scoped row that appears on the palette and executes
through the runtime, fenced to `kind: "action"` with one `main` port each
way. Before that the row here said "declarative" while nothing wired a
spec onto the canvas — the exact ambiguity this table exists to prevent, which is
why it is worth naming that it is now true.

**Triggers are the one family stated only in the prose matrix.** A trigger is a
`NodeManifest.kind`, not an entry-point group, so it has no row *here* — but the
rule above is about the documented answer, not about this dict, and the prose
matrix carries its row. That row is **✅ polling only**: the state a poll
needs and `HttpOperationSpec` deliberately does not carry — a dedupe key and an
optional high-watermark — is what the `Node` resource's `trigger` block adds, over
the polling machinery that already existed. What stays code-only is stated there
too: REST hooks (receiving a vendor callback safely needs an app identity),
opaque server cursors, and backfill.

**Cross-tier parity is stated, never assumed.** Any capability added to one tier
states, in the same change, whether the other tier gets it or why not — here for
families, in the prose matrix for everything else.
"""

from typing import Final, Literal

from tamtree_plugin_sdk.groups import (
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
    GROUP_QUERY_TRANSFORMS,
    GROUP_RECORD_SOURCES,
    GROUP_RERANKERS,
    GROUP_SEARCH_PROVIDERS,
    GROUP_SKILL_SOURCES,
    GROUP_TELEMETRY_EXPORTERS,
    GROUP_TOOLBOX_IMAGES,
    GROUP_TOOLS,
    GROUP_VECTOR_STORES,
)

ExtensionTier = Literal["declarative", "code"]

SUPPORTED_TIERS: Final[dict[str, frozenset[ExtensionTier]]] = {
    # Declarative + code — config covers the common shapes, code is the escape hatch.
    GROUP_NODES: frozenset({"declarative", "code"}),
    GROUP_KNOWLEDGE_SOURCES: frozenset({"declarative", "code"}),
    # Data, no behaviour — either carrier expresses it fully.
    GROUP_CREDENTIAL_TYPES: frozenset({"declarative", "code"}),
    # Declarative is **primary** for both: a `ModelProfile` over LiteLLM
    # covers every hosted embedding/rerank API. The code tier exists for
    # in-process execution alone — a bundled ONNX model or a local runtime, which
    # LiteLLM has no endpoint to call.
    GROUP_EMBEDDING_PROVIDERS: frozenset({"declarative", "code"}),
    GROUP_RERANKERS: frozenset({"declarative", "code"}),
    # Code-only. Each ❌ carries its one-line reason's matrix: wire
    # protocols and index lifecycle for vector stores; the rest are out of scope
    # for v1 and recorded honestly rather than left ambiguous.
    GROUP_VECTOR_STORES: frozenset({"code"}),
    GROUP_TOOLS: frozenset({"code"}),
    GROUP_GUARDRAILS: frozenset({"code"}),
    GROUP_EVAL_JUDGES: frozenset({"code"}),
    GROUP_MEMORY_STORES: frozenset({"code"}),
    GROUP_SKILL_SOURCES: frozenset({"code"}),
    GROUP_CREDENTIAL_PROVIDERS: frozenset({"code"}),
    # Code-only, and it is the *argv* that decides it. A curated backend's
    # contribution is a `compile` that turns validated params into a fixed
    # argument list — the one thing a spec cannot express safely, because the
    # moment a template interpolates a value into a command line the family's
    # whole security claim is gone. A declarative curated tool would be a
    # string-building DSL for subprocess arguments, which is the shape this
    # family exists to make impossible.
    GROUP_CURATED_BACKENDS: frozenset({"code"}),
    # Code-only, and deliberately so. The declarative form of "send
    # spans somewhere" already exists and is not an extension at all: it is
    # `OTEL_TRACES_EXPORTER=otlp` plus the standard `OTEL_*` variables, which
    # core ships in-tree and which every OTLP-compatible platform accepts. This
    # family exists only for the exporter OTLP cannot express — a proprietary
    # wire format, an in-process collector — and that is necessarily code.
    GROUP_TELEMETRY_EXPORTERS: frozenset({"code"}),
    # Code-only, on the telemetry exporters' reasoning. "Call my
    # endpoint" is already declarative, and it is not an extension: an
    # `https_function` connection on the built-in `https` provider reaches any
    # HTTP endpoint. A provider plugin exists for what a spec cannot say — SigV4,
    # an STS token exchange, Entra — and claiming a declarative tier here would
    # promise a YAML runtime that `tamtree new extension --declarative` would
    # then have to refuse.
    GROUP_FUNCTION_PROVIDERS: frozenset({"code"}),
    # Code-only. A source is a vendor's read, write and
    # compare-before-write over its own API — and `update(expect=…)` is exactly
    # the part an `HttpOperationSpec` cannot say. Claiming is the nodes', not
    # the source's, so there is nothing declarative left to offer.
    GROUP_RECORD_SOURCES: frozenset({"code"}),
    # Code-only, on the function providers' reasoning. "Search
    # my endpoint" is already declarative without being an extension: a KB on
    # core's `http` provider reaches any service that speaks
    # `schemas/knowledge-http.yaml`. A provider plugin exists for what that
    # contract cannot say — a vendor's own API, SigV4, a graph query language.
    GROUP_KNOWLEDGE_PROVIDERS: frozenset({"code"}),
    # Code-only. A stage is a transformation of a document or a query —
    # a layout model, a chunking algorithm, an LLM prompt — with no request to
    # describe, so there is nothing an `HttpOperationSpec` could express.
    GROUP_DOCUMENT_PARSERS: frozenset({"code"}),
    GROUP_CHUNKERS: frozenset({"code"}),
    GROUP_CHUNK_ENRICHERS: frozenset({"code"}),
    GROUP_QUERY_TRANSFORMS: frozenset({"code"}),
    # Code-only: a search provider is one HTTP call plus a response
    # mapping, already as small as a declarative spec would be, and it reads a
    # credential, which only code is handed.
    GROUP_SEARCH_PROVIDERS: frozenset({"code"}),
    # Code-only: an image ships a pure parser for its own output, and the
    # params model that bounds its arguments is code by nature.
    GROUP_TOOLBOX_IMAGES: frozenset({"code"}),
    # Code-only, and only the computed half (credential setup steps). A
    # credential type's setup steps and their static guidance are data on
    # `CredentialTypeSpec.setup`, so the declarative tier already has them
    # through `GROUP_CREDENTIAL_TYPES`. What is left here — a quick-create link,
    # a command naming this connection's role — needs code to compute.
    GROUP_CREDENTIAL_SETUP: frozenset({"code"}),
    # GROUP_MODEL_PROVIDERS stays RESERVED — no tier. Chat is served by a
    # `ModelProfile` over LiteLLM, and no in-process case exists. Absent from this
    # table on purpose; `RESERVED_ENTRY_POINT_GROUPS` is what covers it.
    # GROUP_PLUGINS is the ee/ hook carrier, not an extension family.
}
