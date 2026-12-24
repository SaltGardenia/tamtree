"""`tamtree new plugin` / `tamtree new extension --declarative`.

The two authoring tiers each get a scaffold, and which families accept which
tier comes from **one** place: `SUPPORTED_TIERS` (the capability matrix in
machine-readable form). Asking for a tier a family does not support is refused
with the matrix's own reason, which is what makes the matrix operational rather
than decorative.

A wrong stub is worse than no stub — it is what every third party copies, and the
two traps encoded here both *pass boot* and fail at use, so neither the
registry's `isinstance` nor a render test would catch them:

1. **`KnowledgeSource.fetch` is a coroutine that returns an async iterator**, not
   an async generator. `async def fetch(...)` with a bare `yield` is an async
   generator, and `KnowledgeSourceContract` does `await source.fetch(...)`, which
   raises `TypeError: object async_generator can't be used in 'await'
   expression`. The correct shape — awaits in the outer coroutine, an inner
   `async def generate()`, `return generate()` — is what both built-ins use.
   (The spec listed `SkillSource` here too; its `fetch` returns a plain
   `list[SkillDocument]`, so the trap cannot arise there.)

2. **The source families need an explicit `name`.** `PluginRegistry`
   registers under `getattr(instance, "name", entry_point.name)`, but knowledge
   and skill sources resolve by `kind`. Without `name = <that id>` the extension
   registers under the entry-point name and every lookup misses, silently.
   Nodes are the exception: since contracts 2.16.0 the registry keys them by
   `manifest.name` itself, and refuses a `name` that differs. The other families
   that declare no `name` are correct as they are: for them the entry-point name
   *is* the id, and adding one would be the mistake.

Kept beside `scaffold.py` rather than inside it: that module is ~400 lines of
project templates already, and the per-family table below is a second, larger
one. Same package, same `tamtree new` verb, same rendering contract (a pure
path→content map that the CLI writes to disk).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from tamtree_plugin_sdk.groups import (
    ENTRY_POINT_GROUPS,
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
    GROUP_PLUGINS,
    GROUP_QUERY_TRANSFORMS,
    GROUP_RECORD_SOURCES,
    GROUP_RERANKERS,
    GROUP_SEARCH_PROVIDERS,
    GROUP_SKILL_SOURCES,
    GROUP_TELEMETRY_EXPORTERS,
    GROUP_TOOLBOX_IMAGES,
    GROUP_TOOLS,
    GROUP_VECTOR_STORES,
    RESERVED_ENTRY_POINT_GROUPS,
)
from tamtree_plugin_sdk.plugin_manifest import KIND_BY_GROUP, plugin_settings_prefix
from tamtree_plugin_sdk.tiers import ExtensionTier

from tamtree_server.plugins.scaffold import ScaffoldError, slug_to_package, validate_name
from tamtree_server.plugins.scaffold_bodies import (
    CHUNK_ENRICHER_BODY,
    CHUNKER_BODY,
    CREDENTIAL_PROVIDER_BODY,
    CREDENTIAL_SETUP_BODY,
    CREDENTIAL_SETUP_TEST,
    CREDENTIAL_TYPE_BODY,
    CURATED_BACKEND_BODY,
    DOCUMENT_PARSER_BODY,
    EMBEDDING_PROVIDER_BODY,
    EVAL_JUDGE_BODY,
    FUNCTION_PROVIDER_BODY,
    FUNCTION_PROVIDER_TEST,
    GUARDRAIL_BODY,
    KNOWLEDGE_PROVIDER_BODY,
    KNOWLEDGE_SOURCE_BODY,
    MEMORY_STORE_BODY,
    NODE_BODY,
    QUERY_TRANSFORM_BODY,
    RECORD_SOURCE_BODY,
    RERANKER_BODY,
    SEARCH_PROVIDER_BODY,
    SKILL_SOURCE_BODY,
    TELEMETRY_EXPORTER_BODY,
    TOOL_BODY,
    TOOLBOX_IMAGE_BODY,
    VECTOR_STORE_BODY,
)

__all__ = [
    "FAMILIES",
    "TIERS",
    "declarative_gap",
    "family_group",
    "render_declarative_extension_scaffold",
    "render_plugin_scaffold",
    "scaffold_blocker",
    "scaffold_command",
    "tier_refusal",
]

# The family name a user types is the entry-point group without its prefix —
# the same vocabulary `/api/extensions` puts in its URLs. Derived, never a second
# list: a family added to `ENTRY_POINT_GROUPS` is scaffoldable the same day.
_PREFIX = "tamtree."
FAMILIES: dict[str, str] = {
    group.removeprefix(_PREFIX): group
    for group in sorted(ENTRY_POINT_GROUPS)
    if group not in RESERVED_ENTRY_POINT_GROUPS and group != GROUP_PLUGINS
}


def family_group(family: str) -> str:
    """The entry-point group a family name refers to, or `ScaffoldError`."""
    group = FAMILIES.get(family)
    if group is None:
        reserved = f"{family}" in {g.removeprefix(_PREFIX) for g in RESERVED_ENTRY_POINT_GROUPS}
        if reserved:
            raise ScaffoldError(
                f"family {family!r} is reserved and not implemented in v1 — "
                "there is no authoring path for it, so a scaffold would be a lie"
            )
        raise ScaffoldError(f"unknown family {family!r} (known: {', '.join(sorted(FAMILIES))})")
    return group


# Both authoring tiers, in a fixed order so anything enumerating them (the
# `/api/extensions/scaffolds` inventory) is deterministic. Sorted, so the order
# is a fact rather than an editorial choice.
TIERS: tuple[ExtensionTier, ...] = ("code", "declarative")


def scaffold_command(family: str, tier: ExtensionTier, name: str = "<name>") -> str:
    """The exact `tamtree new …` invocation that scaffolds `family` at `tier`.

    One definition, three readers: the refusal hint below, the CLI's own
    `new plugin` / `new extension --declarative` argument shape, and the
    `/api/extensions/scaffolds` inventory the studio's Develop tab renders. A
    second, hand-written copy is exactly how a documented command drifts from
    the one the CLI actually accepts.
    """
    if tier == "code":
        return f"tamtree new plugin {name} --family {family}"
    return f"tamtree new extension {name} --declarative --family {family}"


def tier_refusal(family: str, group: str, tier: ExtensionTier) -> str | None:
    """Why the capability matrix forbids this family/tier pair, or `None`."""
    from tamtree_plugin_sdk.tiers import SUPPORTED_TIERS

    supported = SUPPORTED_TIERS.get(group, frozenset())
    if tier in supported:
        return None
    other: ExtensionTier = "code" if tier == "declarative" else "declarative"
    hint = f"use `{scaffold_command(family, other)}` instead"
    return (
        f"family {family!r} does not support the {tier} tier "
        f"(supported: {', '.join(sorted(supported)) or 'none'}) — the capability "
        f"matrix says why. {hint if other in supported else 'This family is not authorable.'}"
    )


# The declarative tier renders a resource YAML, and only `KnowledgeSource`
# has a resource schema so far — so several families the matrix *does* allow the
# tier for still cannot be scaffolded today. Stated once, so the refusal in
# `render_declarative_extension_scaffold` and any inventory of what `tamtree new`
# can actually do cannot disagree about which.
_DECLARATIVE_RESOURCE_GROUPS: frozenset[str] = frozenset({GROUP_KNOWLEDGE_SOURCES})


def declarative_gap(family: str, group: str) -> str | None:
    """Why a matrix-allowed declarative pair still has no scaffold, or `None`."""
    if group in _DECLARATIVE_RESOURCE_GROUPS:
        return None
    # The "only X" list is read off `_DECLARATIVE_RESOURCE_GROUPS` itself, not
    # retyped — a second group added there without updating a hardcoded name
    # here is exactly the kind of drift this whole module exists to prevent.
    scaffoldable = ", ".join(
        f"`{name}`" for name, g in sorted(FAMILIES.items()) if g in _DECLARATIVE_RESOURCE_GROUPS
    )
    return (
        f"family {family!r} supports the declarative tier, but no resource schema "
        f"ships for it yet — only {scaffoldable} can be scaffolded declaratively "
        "today."
    )


def scaffold_blocker(family: str, tier: ExtensionTier) -> str | None:
    """Why `tamtree new` refuses this pair today, or `None` when it works.

    Composes the two distinct reasons — the matrix forbidding the tier outright,
    and the tier being allowed but having no template yet — in the order the
    render functions themselves check them, so this answer and theirs cannot
    disagree. `ScaffoldError` for an unknown family, as `family_group` does.
    """
    group = family_group(family)
    refusal = tier_refusal(family, group, tier)
    if refusal is not None:
        return refusal
    return declarative_gap(family, group) if tier == "declarative" else None


def _require_tier(family: str, group: str, tier: ExtensionTier) -> None:
    """Refuse a family/tier pair the capability matrix does not allow."""
    refusal = tier_refusal(family, group, tier)
    if refusal is not None:
        raise ScaffoldError(refusal)


# -- the per-family table ------------------------------------------------------


@dataclass(frozen=True)
class _Family:
    """Everything the code-tier templates need to know about one family."""

    protocol: str  # the SDK Protocol the stub implements
    contract: str  # the `tamtree_plugin_sdk.testing` base its test subclasses
    factory: str  # the contract base's factory method to override
    body: str  # the stub implementation, `__CLASS__`/`__NAME__`-templated
    imports: tuple[str, ...] = ()  # names imported from `tamtree_plugin_sdk`
    # Third-party distributions the stub imports directly. pydantic arrives
    # transitively with the SDK, but a package that imports a name declares it:
    # a transitive pin is not a promise, and the day the SDK stops re-exporting
    # it the author's build breaks for a reason nothing in their tree explains.
    dependencies: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()  # minimal `tamtree-plugin.toml` permissions
    entry_point_target: str = "__PKG__:__CLASS__"
    # True where resolution keys on something other than the registered name, so
    # the stub must set `name` explicitly (trap 2). Recorded per family rather
    # than inferred: getting it backwards is as bad as omitting it.
    needs_explicit_name: bool = True
    extra_notes: tuple[str, ...] = field(default=())
    # A contract test to render instead of `_PLUGIN_CONTRACT_TEST`, for a family
    # whose contract base needs more than the factory — a function provider's
    # suite also asks for a connection per scenario, and a stub that left that
    # unimplemented would render a suite that fails on day one.
    contract_test: str | None = None


_TABLE: dict[str, _Family] = {
    GROUP_GUARDRAILS: _Family(
        protocol="GuardrailDetector",
        contract="GuardrailDetectorContract",
        factory="make_detector",
        body=GUARDRAIL_BODY,
        imports=("DetectorVerdict", "ExtensionManifest", "GuardrailContext", "ParamField"),
    ),
    GROUP_EVAL_JUDGES: _Family(
        protocol="EvalJudge",
        contract="EvalJudgeContract",
        factory="make_judge",
        body=EVAL_JUDGE_BODY,
        imports=("ExtensionManifest", "JudgeScore"),
    ),
    GROUP_TELEMETRY_EXPORTERS: _Family(
        protocol="TelemetryExporter",
        contract="TelemetryExporterContract",
        factory="make_exporter",
        body=TELEMETRY_EXPORTER_BODY,
        imports=("ExtensionManifest",),
    ),
    GROUP_FUNCTION_PROVIDERS: _Family(
        protocol="FunctionProvider",
        contract="FunctionProviderContract",
        factory="make_provider",
        body=FUNCTION_PROVIDER_BODY,
        imports=(
            "Accepted",
            "ExtensionManifest",
            "FunctionConnection",
            "FunctionNotFound",
            "FunctionPage",
            "FunctionRef",
            "FunctionReply",
            "FunctionRequestTooLarge",
            "FunctionSummary",
            "FunctionThrottled",
            "FunctionTrustError",
            "Invocation",
            "PollHandle",
            "PollStatus",
            "ProviderLimits",
        ),
        contract_test=FUNCTION_PROVIDER_TEST,
    ),
    GROUP_DOCUMENT_PARSERS: _Family(
        protocol="DocumentParser",
        contract="DocumentParserContract",
        factory="make_parser",
        body=DOCUMENT_PARSER_BODY,
        imports=("Block", "ExtensionManifest", "PipelineContext"),
    ),
    GROUP_CHUNKERS: _Family(
        protocol="Chunker",
        contract="ChunkerContract",
        factory="make_chunker",
        body=CHUNKER_BODY,
        imports=("Block", "ChunkDraft", "ChunkerConfig", "ExtensionManifest"),
    ),
    GROUP_CHUNK_ENRICHERS: _Family(
        protocol="ChunkEnricher",
        contract="ChunkEnricherContract",
        factory="make_enricher",
        body=CHUNK_ENRICHER_BODY,
        imports=("ChunkDraft", "DocumentInfo", "ExtensionManifest", "PipelineContext"),
    ),
    GROUP_QUERY_TRANSFORMS: _Family(
        protocol="QueryTransform",
        contract="QueryTransformContract",
        factory="make_transform",
        body=QUERY_TRANSFORM_BODY,
        imports=("ConversationTurn", "ExtensionManifest", "PipelineContext", "QueryVariant"),
    ),
    GROUP_KNOWLEDGE_PROVIDERS: _Family(
        protocol="KnowledgeProvider",
        contract="KnowledgeProviderContract",
        factory="make_provider",
        body=KNOWLEDGE_PROVIDER_BODY,
        imports=(
            "ExtensionManifest",
            "IngestDocument",
            "IngestOutcome",
            "ProviderCapabilities",
            "RetrievalPayload",
            "RetrievalRequest",
            "RetrievalUsed",
            "RetrievedChunk",
        ),
    ),
    GROUP_RECORD_SOURCES: _Family(
        protocol="RecordSource",
        contract="RecordSourceContract",
        factory="make_source",
        body=RECORD_SOURCE_BODY,
        imports=(
            "ExecutionContext",
            "ExtensionManifest",
            "Record",
            "RecordColumn",
            "RecordConflict",
            "RecordFilter",
            "RecordMarker",
            "RecordNotFound",
            "RecordQuery",
            "RecordRef",
            "RecordSchema",
            "apply_query",
            "matches",
        ),
    ),
    GROUP_SEARCH_PROVIDERS: _Family(
        protocol="SearchProvider",
        contract="SearchProviderContract",
        factory="make_provider",
        body=SEARCH_PROVIDER_BODY,
        imports=(
            "ExtensionManifest",
            "SafeHttpClient",
            "SearchProviderError",
            "SearchResult",
        ),
        permissions=("network",),
    ),
    GROUP_TOOLBOX_IMAGES: _Family(
        protocol="ToolboxImage",
        contract="ToolboxImageContract",
        factory="make_image",
        body=TOOLBOX_IMAGE_BODY,
        imports=("ToolboxLimits",),
        dependencies=("pydantic",),
        extra_notes=(
            "The Toolbox agent runs the image, never the plugin: point `image` "
            "at the tool's real digest and replace `command` and `parse` with "
            "the tool's own flags and output.",
        ),
    ),
    GROUP_CREDENTIAL_SETUP: _Family(
        protocol="CredentialSetupProvider",
        contract="CredentialSetupProviderContract",
        factory="make_provider",
        body=CREDENTIAL_SETUP_BODY,
        imports=(
            "ExtensionManifest",
            "LinkBlock",
            "SetupBlock",
            "SetupContext",
            "TextBlock",
            "ValueBlock",
        ),
        contract_test=CREDENTIAL_SETUP_TEST,
    ),
    GROUP_MEMORY_STORES: _Family(
        protocol="MemoryStore",
        contract="MemoryStoreContract",
        factory="make_store",
        body=MEMORY_STORE_BODY,
        imports=("ExtensionManifest", "MemoryRecord"),
        needs_explicit_name=False,
    ),
    GROUP_KNOWLEDGE_SOURCES: _Family(
        protocol="KnowledgeSource",
        contract="KnowledgeSourceContract",
        factory="make_source",
        body=KNOWLEDGE_SOURCE_BODY,
        imports=("ExtensionManifest", "IngestContext", "ParamField", "SourceDocument"),
    ),
    GROUP_SKILL_SOURCES: _Family(
        protocol="SkillSource",
        contract="SkillSourceContract",
        factory="make_source",
        body=SKILL_SOURCE_BODY,
        imports=("ExtensionManifest", "SkillDocument"),
    ),
    GROUP_VECTOR_STORES: _Family(
        protocol="VectorStoreAdapter",
        contract="VectorStoreAdapterContract",
        factory="make_adapter",
        body=VECTOR_STORE_BODY,
        imports=(
            "AdapterCapabilities",
            "Chunk",
            "ExtensionManifest",
            "ParamField",
            "ScoredChunk",
            "VectorStoreAdapterBase",
        ),
        needs_explicit_name=False,
    ),
    GROUP_EMBEDDING_PROVIDERS: _Family(
        protocol="EmbeddingProvider",
        contract="EmbeddingProviderContract",
        factory="make_provider",
        body=EMBEDDING_PROVIDER_BODY,
        imports=("ExtensionManifest",),
    ),
    GROUP_RERANKERS: _Family(
        protocol="Reranker",
        contract="RerankerContract",
        factory="make_reranker",
        body=RERANKER_BODY,
        imports=("ExtensionManifest", "ScoredChunk"),
    ),
    GROUP_CREDENTIAL_PROVIDERS: _Family(
        protocol="CredentialProvider",
        contract="CredentialProviderContract",
        factory="make_provider",
        body=CREDENTIAL_PROVIDER_BODY,
        imports=("ExtensionManifest",),
        permissions=("secrets",),
        needs_explicit_name=False,
    ),
    GROUP_TOOLS: _Family(
        protocol="ToolRuntime",
        contract="ToolRuntimeContract",
        factory="make_runtime",
        body=TOOL_BODY,
        imports=(
            "BinaryPutter",
            "ExtensionManifest",
            "ToolLimits",
            "ToolResult",
            "ToolSpec",
        ),
        needs_explicit_name=False,
    ),
    GROUP_NODES: _Family(
        protocol="Node",
        contract="NodeContract",
        factory="make_node",
        body=NODE_BODY,
        imports=(
            "ExecutionContext",
            "Item",
            "NodeManifest",
            "ParamField",
            "PortSpec",
        ),
    ),
    GROUP_CURATED_BACKENDS: _Family(
        protocol="CuratedBackend",
        contract="CuratedBackendContract",
        factory="make_backend",
        body=CURATED_BACKEND_BODY,
        imports=(
            "CompiledCommand",
            "CuratedCompileError",
            "MediaLimits",
            "Preset",
            "PresetOutput",
        ),
        dependencies=("pydantic",),
        extra_notes=(
            "The host runs this backend inside its own sandbox — the plugin "
            "never starts a process. Keep `compile` pure and `resolve_binary` "
            "the only method that touches the filesystem.",
        ),
    ),
    GROUP_CREDENTIAL_TYPES: _Family(
        protocol="CredentialTypeSpec",
        contract="",  # data, not an implementation — no contract base exists
        factory="",
        body=CREDENTIAL_TYPE_BODY,
        imports=("CredentialFieldSpec", "CredentialTypeSpec"),
        needs_explicit_name=False,
    ),
}


# -- the code tier -------------------------------------------------------------


def render_plugin_scaffold(
    name: str,
    *,
    family: str,
    body: str | None = None,
    imports: tuple[str, ...] | None = None,
    extra_dependencies: tuple[str, ...] = (),
) -> dict[str, str]:
    """Return {relative path: file content} for a code-tier plugin distribution.

    `name` is the distribution name (`acme-tickets`); the extension registers
    under the same string, so one name is all an author has to choose.

    `body`, `imports` and `extra_dependencies` exist for `tamtree extension eject`,
    which renders **these** templates pre-filled from a declarative spec rather
    than shipping its own. That is the whole reason eject is safe to add: the two
    traps this module encodes (the coroutine-returning-iterator shape, the
    explicit `name`/`kind`) apply to ejected output automatically, and cannot
    drift, because there is one set of templates. If a future pre-fill needs
    something these parameters cannot express, widen them — do not fork.
    """
    group = family_group(family)
    _require_tier(family, group, "code")
    validate_name(name)
    if name.startswith("test"):
        # Guarded here because the render is otherwise valid and the failure —
        # pytest collecting the plugin module as a test module — is baffling.
        raise ScaffoldError(f"{name!r} must not start with 'test' — pytest would collect it")
    pkg = slug_to_package(name)
    spec = _TABLE[group]
    if body is not None:
        # `replace` rather than a second table, so the trap machinery, the
        # contract-test subclass and the manifest all keep applying. The stdlib
        # imports are still *derived* from the body (`_plugin_module`); only the
        # `tamtree_plugin_sdk` names have to be stated, because a pre-filled body
        # uses a different set from the stub it replaces.
        spec = replace(spec, body=body, imports=imports if imports is not None else spec.imports)
    cls = "".join(part.capitalize() for part in pkg.split("_"))

    def fill(template: str) -> str:
        return (
            template.replace("__CLASS__", cls)
            .replace("__PKG__", pkg)
            .replace("__FAMILY__", family)
            .replace("__GROUP__", group)
            .replace("__KIND__", KIND_BY_GROUP[group])
            .replace("__PROTOCOL__", spec.protocol)
            .replace("__CONTRACT__", spec.contract)
            .replace("__FACTORY__", spec.factory)
            # Derived from the same helper the manifest validator uses, so the
            # commented example a scaffold hands out is one that would validate.
            .replace("__SETTINGS_PREFIX__", plugin_settings_prefix(name))
            .replace("__NAME__", name)
        )

    files = {
        "pyproject.toml": fill(_PLUGIN_PYPROJECT)
        .replace("__PERMISSIONS__", _toml_list(spec.permissions))
        .replace(
            "__DEPENDENCIES__",
            _toml_list(("tamtree-plugin-sdk", *spec.dependencies, *extra_dependencies)),
        ),
        "README.md": fill(_PLUGIN_README),
        ".gitignore": ".venv/\n__pycache__/\ndist/\n*.egg-info/\n",
        f"{pkg}/__init__.py": fill(_plugin_module(spec)),
        f"{pkg}/py.typed": "",
        f"{pkg}/tamtree-plugin.toml": fill(_PLUGIN_MANIFEST).replace(
            "__PERMISSIONS__", _toml_list(spec.permissions)
        ),
        "tests/__init__.py": "",
    }
    if spec.contract:
        files["tests/test_contract.py"] = fill(spec.contract_test or _PLUGIN_CONTRACT_TEST)
    else:
        files["tests/test_spec.py"] = fill(_CREDENTIAL_TYPE_TEST)
    return files


def _toml_list(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(f'"{value}"' for value in values) + "]"


def _plugin_module(spec: _Family) -> str:
    """Assemble the stub module, imports derived from the body it will carry.

    Derived rather than declared per family so the two cannot drift: an unused
    import is a ruff error in the author's own repo on day one, and the whole
    point of a scaffold is that it is green when it lands.
    """
    body = spec.body
    # Derived from the body, not from `spec.contract`: a family whose Protocol
    # declares plain instance attributes cannot use `ClassVar` at all (mypy
    # --strict refuses "expected instance variable, got class variable"), so
    # tying the import to the contract base would render an unused import for it.
    typing_names = ["ClassVar"] if "ClassVar[" in body else []
    if "Literal[" in body:
        typing_names.append("Literal")
    if "Any" in body:
        typing_names.append("Any")
    if "cast(" in body:
        typing_names.append("cast")
    abc_names = [
        name
        for name, marker in (
            ("AsyncIterator", "AsyncIterator"),
            ("Mapping", "Mapping["),
            ("Sequence", "Sequence["),
        )
        if marker in body
    ]
    stdlib: list[str] = []
    # A plain `import x` sorts above the `from` imports in the same section, and
    # one `collections.abc` line carries every name — both are what ruff would
    # rewrite the file to, and a scaffold ruff would reformat is not green when
    # it lands.
    if "json." in body:
        stdlib.append("import json")
    if "shutil." in body:
        stdlib.append("import shutil")
    if abc_names:
        stdlib.append(f"from collections.abc import {', '.join(sorted(abc_names))}")
    if typing_names:
        stdlib.append(f"from typing import {', '.join(sorted(set(typing_names)))}")

    # pydantic is the one third-party import a body may need: a family whose
    # contract *is* a validated model (a curated preset's `params_model`) cannot
    # express its own stub without it.
    pydantic_names = sorted(
        {name for name in ("BaseModel", "ConfigDict", "Field") if f"{name}(" in body}
        | ({"BaseModel"} if "BaseModel" in body else set())
    )

    # The runtime lives in `tamtree_nodes`, not the SDK — it is an
    # implementation, not a contract. Only an ejected body reaches for it,
    # and deriving the import from the body keeps that one line from needing its
    # own parameter, exactly as the stdlib imports above do.
    runtime = sorted(
        name for name in ("execute_operation", "execute_operation_for_items") if f"{name}(" in body
    )
    header = ['"""__NAME__ — a Tamtree __FAMILY__ extension (code tier)."""', ""]
    header.extend([*stdlib, ""] if stdlib else [])
    if pydantic_names:
        header.extend([f"from pydantic import {', '.join(pydantic_names)}", ""])
    if runtime:
        # Before the facade import: `tamtree_nodes` sorts first, and a scaffold
        # whose imports ruff would reorder is not green when it lands.
        header.append(f"from tamtree_nodes.declarative import {', '.join(runtime)}")
    header.append(_import_line(sorted(spec.imports)))
    header.extend(["", "", ""])
    return "\n".join(header) + body + _plugin_module_tail(spec)


def _import_line(names: list[str]) -> str:
    """`from tamtree_plugin_sdk import ...`, wrapped the way ruff format would."""
    flat = f"from tamtree_plugin_sdk import {', '.join(names)}"
    if len(flat) <= 100:
        return flat
    inner = "\n".join(f"    {name}," for name in names)
    return f"from tamtree_plugin_sdk import (\n{inner}\n)"


def _plugin_module_tail(spec: _Family) -> str:
    if not spec.contract:
        return (
            "\n\n# The `__GROUP__` entry point points at this spec.\nCREDENTIAL_TYPE = __CLASS__\n"
        )
    return (
        "\n\n# The `__GROUP__` entry point target. A list is also accepted, if this\n"
        "# distribution ships more than one.\n"
        "EXTENSION = __CLASS__()\n"
    )


_PLUGIN_PYPROJECT = """\
[project]
name = "__NAME__"
version = "0.1.0"
description = "A Tamtree __FAMILY__ extension."
requires-python = ">=3.12"
license = "Apache-2.0"
dependencies = __DEPENDENCIES__

[project.optional-dependencies]
testing = ["tamtree-plugin-sdk[testing]"]

# Discovery is by entry point: `pip install` this wheel and the PluginRegistry
# finds it at boot. The entry-point *name* matters — for some families it is the
# id the extension resolves under. See README.md.
[project.entry-points."__GROUP__"]
__NAME__ = "__PKG__:EXTENSION"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["__PKG__"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
"""


_PLUGIN_MANIFEST = """\
# The distribution manifest the registry validates at boot. It lives
# *inside* the import package, not next to pyproject.toml — that is where
# `importlib.resources` reads it from in an installed wheel.
[plugin]
name = "__NAME__"
version = "0.1.0"
kinds = ["__KIND__"]

[capabilities]
# Declare only what you use. `network` covers `host.http()`, `secrets` covers
# credentials, `database` gates `host.db()` and is refused unless declared —
# a plugin that declares `database` is self-host / verified-image only.
permissions = __PERMISSIONS__

# Deployment config this plugin reads through `host.setting()` — your service's
# URL, a timeout, a feature toggle. Declaring a key is what puts it on the
# allowlist; undeclared keys read as None. Every key must start with
# `__SETTINGS_PREFIX__` (your plugin's namespace), and none may look like a
# secret — no KEY, SECRET, TOKEN, PASSWORD or DSN in the name. Secrets belong in
# the credential system, which encrypts them and audits every decrypt; these are
# read from the environment and listed by name in the boot inventory.
# settings = ["__SETTINGS_PREFIX__ENDPOINT", "__SETTINGS_PREFIX__TIMEOUT_S"]

[contracts]
sdk = "^2.0"

[entry_points]
"__GROUP__" = "__PKG__:EXTENSION"
"""


_PLUGIN_CONTRACT_TEST = '''\
"""Conformance for __NAME__.

`__CONTRACT__` is the SDK's contract suite for this family: subclass it, override
its factory, and pytest collects the whole suite. `tamtree plugin test .` runs
exactly this. Keep it — the registry's boot-time check verifies member
*presence* only, so a method with the wrong signature passes boot and fails at
use. This suite (and mypy over it) is what catches that.
"""

from tamtree_plugin_sdk import __PROTOCOL__
from tamtree_plugin_sdk.testing import __CONTRACT__

from __PKG__ import __CLASS__


class Test__CLASS__(__CONTRACT__):
    def __FACTORY__(self) -> __PROTOCOL__:
        return __CLASS__()
'''


_CREDENTIAL_TYPE_TEST = '''\
"""__NAME__ declares a well-formed credential type.

There is no contract-test base for this family: it carries data, so the checks
that matter are that the spec validates and that its `type` equals the name the
entry point registers it under — a mismatch is refused at boot.
"""

from tamtree_plugin_sdk import CredentialTypeSpec

from __PKG__ import CREDENTIAL_TYPE


def test_spec_is_valid() -> None:
    assert isinstance(CREDENTIAL_TYPE, CredentialTypeSpec)
    assert CREDENTIAL_TYPE.fields


def test_type_matches_the_registered_name() -> None:
    """The entry-point name in pyproject.toml. Boot refuses a mismatch."""
    assert CREDENTIAL_TYPE.type == "__NAME__"
'''


_PLUGIN_README = """\
# __NAME__

A Tamtree **__FAMILY__** extension, code tier: a Python class behind the
`__PROTOCOL__` Protocol, discovered through the `__GROUP__` entry point and
loaded at boot.

## Develop

```sh
uv sync
uv run pytest                 # the SDK contract suite
tamtree plugin test .         # what Tamtree itself runs: manifest + contracts
```

## Install it into an instance

Code plugins load only from packages installed in the image or venv at boot —
there is no runtime install API. So:

1. `pip install __NAME__` into the image (see `deploy/docker/third-party-plugins.txt`
   in the Tamtree repo for the requirements-file + Dockerfile-stage pattern).
2. Add `__NAME__` to `TAMTREE_PLUGINS_ALLOWED` — installed-but-unlisted is
   refused at boot, deliberately.
3. Restart. Discovery is boot-time.

For local iteration, `TAMTREE_DEV_PLUGINS_DIR` editable-installs a directory of
checkouts at boot. It is dev-only: a production boot with it set refuses to start.

## What the boot checks, and what it does not

The registry verifies your `tamtree-plugin.toml` (contract semver, declared kinds,
permissions) and that your class has every member `__PROTOCOL__` declares. It
checks **presence, not shape** — a method with the wrong signature passes boot
and fails when something calls it. `tests/` is what catches that, via the
contract suite and mypy. Do not delete it.

## Structure

- `__PKG__/__init__.py` — the implementation and the entry-point target.
- `__PKG__/tamtree-plugin.toml` — the manifest, **inside** the package.
- `tests/` — the contract suite.

See https://docs.tamtree.io/developer-guide/package/extension-contracts/ for the full interface
reference.
"""


# -- the declarative tier ------------------------------------------------------


def render_declarative_extension_scaffold(name: str, *, family: str) -> dict[str, str]:
    """Return {relative path: file content} for a declarative extension.

    No Python and no wheel: a YAML resource that ships inside a template package
    and installs at runtime through the normal import pipeline — which is what
    makes this the one authoring path that works on a hosted, multi-tenant install.
    """
    group = family_group(family)
    _require_tier(family, group, "declarative")
    # Honest rather than approximate: the matrix says these families accept the
    # tier, but only `KnowledgeSource` has a resource schema so far.
    gap = declarative_gap(family, group)
    if gap is not None:
        raise ScaffoldError(gap)
    pkg_dir = slug_to_package(name).replace("_", "-")

    def fill(template: str) -> str:
        return template.replace("__NAME__", name).replace("__FAMILY__", family)

    return {
        f"knowledge-sources/{pkg_dir}.yaml": fill(_DECLARATIVE_RESOURCE),
        "README.md": fill(_DECLARATIVE_README),
    }


_DECLARATIVE_RESOURCE = """\
# A declarative knowledge source. No Python, no wheel, no restart: this
# file ships inside a template package and installs at runtime through the normal
# import pipeline — secret-scanned, draft-installed, slot-bound, promotion-gated.
#
# `params` + `credentials` + `display_name` **are** an ExtensionManifest in YAML
# form, so the studio renders this source's configuration form with no
# source-specific frontend code.
apiVersion: tamtree.dev/v1
kind: KnowledgeSource
metadata:
  name: __NAME__
spec:
  # The `source_kind` documents reference. Must be unique on the instance — a
  # code plugin of the same name wins, and the install is refused rather than
  # silently shadowed.
  kind: __NAME__
  display_name: __NAME__
  description: Replace this with where the documents come from.

  # What the user fills in. Same field vocabulary as a node's params, so
  # `display_options.show` and `load_options_method` work here too.
  params:
    - name: project
      label: Project
      type: string
      required: true

  # Declared, then bound to a real credential at install. `{credential.*}` may
  # appear in headers, query, body or `auth` — never in the URL's scheme or host,
  # where a redirect could exfiltrate the secret itself.
  credentials:
    - type: api_key

  # The generic declarative runtime interprets this — one executor, every declarative
  # family. `{param.x}` is substituted from the config above.
  operation:
    url: https://api.example.com/v1/projects/{param.project}/documents
    method: GET
    auth:
      kind: bearer
      credential_field: api_key
    pagination:
      mode: cursor
      cursor_param: cursor
      cursor_path: meta.next_cursor
      page_size: 100
      max_pages: 10
    response:
      format: json
      record_path: data.items

  # How one fetched record becomes an indexable document.
  records:
    id_key: id
    embed_keys: [title, body]      # concatenated into the indexed text
    metadata_keys: [status, owner] # carried for filtering; never also embedded
    uri_key: html_url
"""


_DECLARATIVE_README = """\
# __NAME__ — a declarative __FAMILY__ extension

YAML, no Python. This is the tier that installs **at runtime, on a hosted install,
with no operator involvement** — because it is data, not code.

## Install it

A declarative extension ships inside a template package:

```sh
tamtree template package .            # bundle this directory
tamtree template install <package>    # into any workspace
```

The import pipeline secret-scans the package, installs it as a draft, asks for
any credential the resource declares, and gates promotion. No `pip install`, no
restart, no operator.

## Iterate

`tamtree template validate .` parses the resource and checks it before you ship:
every `{param.x}` must name a declared param, `{credential.y}` needs a declared
credential, and a credential in the URL's scheme or host is refused outright.
Those are validation-time errors on purpose — the alternative is a confusing
runtime failure on someone else's instance, days after install.

## When to reach for the code tier instead

When a spec cannot express it: a vendor SDK, pagination this runtime does not
model, an in-process model, index lifecycle management. Then
`tamtree new plugin <name> --family <family>` — and accept that it installs into
an image at build time rather than at runtime.
"""
