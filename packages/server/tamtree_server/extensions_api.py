"""§17.8 `/api/extensions` — one inventory and one probe for every family (G9).

Closes M3's UI half and M6. Before this, the frontend learned what it could
offer by asking a *per-vendor* question: `/api/vector-stores` returned three
fields, an Ollama probe lived at its own route with a hardcoded model-name
heuristic, and every bring-your-own connector needed a hand-written React form
listing its fields. That is the shape that puts vendors in core — each new one is
a route, a form and a release.

Here instead: **the manifest is the API.** One listing merges both tiers and
returns each extension's `ExtensionManifest`, which already describes its params
and credentials in the same `ParamField` vocabulary the studio's param renderers
speak (D-G2). The UI branches on `tier` only to show provenance; it never
branches on vendor.

`/api/vector-stores` stays as a superset-compatible alias while the frontend
migrates — same three fields, marked deprecated in the OpenAPI description. It is
not removed here.

`/api/extensions/scaffolds` (B5) is the same idea one step earlier: not what this
instance *has* loaded, but what the CLI can *author*. It exists so the studio's
Develop tab reads §17.8's capability matrix from the code that enforces it rather
than carrying a second, hand-written copy of it.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from tamtree_plugin_sdk import ExtensionManifest, extension_manifest_of
from tamtree_plugin_sdk.groups import (
    ENTRY_POINT_GROUPS,
    GROUP_EMBEDDING_PROVIDERS,
    GROUP_KNOWLEDGE_PROVIDERS,
    GROUP_PLUGINS,
    GROUP_VECTOR_STORES,
    RESERVED_ENTRY_POINT_GROUPS,
)
from tamtree_plugin_sdk.tiers import SUPPORTED_TIERS, ExtensionTier
from tamtree_plugin_sdk.vectorstore import (
    AttachableCollections,
    ChunkIterable,
    ConnectionConfigurable,
    NeighborSearchable,
)

from tamtree_server.auth import WorkspaceDep, require_workspace
from tamtree_server.declarative_extensions import (
    DECLARATIVE_SPEC_MODELS,
    declarative_extension_rows,
)
from tamtree_server.declarative_ops import run_operation_once
from tamtree_server.plugins_api import disabled_plugins
from tamtree_server.scaffold_extension import (
    FAMILIES,
    TIERS,
    scaffold_blocker,
    scaffold_command,
)
from tamtree_server.settings import Settings
from tamtree_server.v1 import ApiError, DepsDep, V1Deps

__all__ = ["extensions_router", "family_group"]

extensions_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

# The URL-facing family name is the entry-point group without its prefix, so
# `tamtree.vector_stores` is `vector_stores`. One vocabulary, two spellings of
# the same thing — never a third list to keep in sync.
_PREFIX = "tamtree."
_FAMILIES: dict[str, str] = {
    group.removeprefix(_PREFIX): group
    for group in ENTRY_POINT_GROUPS
    if group not in RESERVED_ENTRY_POINT_GROUPS and group != GROUP_PLUGINS
}

# One list, two consumers: this endpoint validates rows through it, and H1's
# version check normalizes through it. A second copy here would be a family that
# gains the tier in one place and not the other.
_DECLARATIVE_SPECS = DECLARATIVE_SPEC_MODELS

# A dropdown a human scrolls. The spec-level `max_pages <= 3` bound already keeps
# the fetch small; this bounds what reaches the browser when a vendor's page size
# is large.
MAX_OPTIONS = 500


def family_group(family: str) -> str:
    """The entry-point group a URL family name refers to."""
    group = _FAMILIES.get(family)
    if group is None:
        raise ApiError(
            404,
            "not_found",
            f"unknown extension family {family!r} (known: {sorted(_FAMILIES)})",
        )
    return group


class ExtensionOut(BaseModel):
    name: str
    family: str
    tier: str
    manifest: ExtensionManifest
    declared: bool = Field(
        description=(
            "False when the implementation declares no ExtensionManifest and the one "
            "above was synthesized from its registered name. An author reading the "
            "inventory can tell 'not yet declared' from 'declared minimally'."
        )
    )
    capabilities: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Family-specific facts the UI needs beyond the manifest — "
            "AdapterCapabilities for vector stores, `dim` for embedding providers. "
            "Absent where a family has none."
        ),
    )
    plugin: str | None = None
    enabled: bool = True
    #: knowledge-plugins B1: for a knowledge provider, this API process's breaker
    #: for it in the caller's workspace — `healthy`, `degraded` or `open`.
    #: `None` for every other family, which has no breaker.
    health: Literal["healthy", "degraded", "open"] | None = None


class ExtensionPage(BaseModel):
    items: list[ExtensionOut]


class ScaffoldTierOut(BaseModel):
    """One family's answer for one authoring tier (B5)."""

    tier: str = Field(description='"code" or "declarative".')
    supported: bool = Field(
        description=(
            "§17.8's capability matrix (`SUPPORTED_TIERS`) accepts this family/tier "
            "pair. Says nothing about whether a scaffold exists for it yet — see "
            "`command`."
        )
    )
    command: str | None = Field(
        default=None,
        description=(
            "The exact `tamtree new …` invocation, with `<name>` where the author "
            "types theirs. Null when `tamtree new` would refuse the pair today, so a "
            "UI cannot offer a command the CLI does not accept."
        ),
    )
    unavailable: str | None = Field(
        default=None,
        description=(
            "Why `tamtree new` refuses, in its own words — either the matrix "
            "forbidding the tier, or the tier being allowed with no template shipped "
            "yet. Null exactly when `command` is set."
        ),
    )


class ScaffoldFamilyOut(BaseModel):
    family: str = Field(
        description="The URL-facing family name — the entry-point group without `tamtree.`."
    )
    group: str = Field(description="The entry-point group itself, e.g. `tamtree.nodes`.")
    tiers: list[ScaffoldTierOut]


class ScaffoldFamilyPage(BaseModel):
    items: list[ScaffoldFamilyOut]


def _scaffold_tier(family: str, group: str, tier: ExtensionTier) -> ScaffoldTierOut:
    """One cell of the matrix, derived rather than restated.

    `supported` reads `SUPPORTED_TIERS` directly; `unavailable` is the CLI's own
    refusal for the pair; `command` is the CLI's own command string, and is
    populated only when nothing refuses it. A family that gains a tier, or a tier
    that gains a template, changes this response the same day with no edit here.
    """
    blocker = scaffold_blocker(family, tier)
    return ScaffoldTierOut(
        tier=tier,
        supported=tier in SUPPORTED_TIERS.get(group, frozenset()),
        command=None if blocker else scaffold_command(family, tier),
        unavailable=blocker,
    )


class ProbeRequest(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)
    credential_id: str | None = None
    item: dict[str, Any] | None = Field(
        default=None,
        description=(
            "A sample input item for a declarative node whose operation is "
            "`per_item` and references `{item.*}` (H6). Without one such an "
            "operation cannot be rendered, and the probe says so rather than "
            "substituting an empty value."
        ),
    )


class OptionsRequest(BaseModel):
    # The form's *current* state, so an operation can depend on an earlier
    # answer — pick a project, then list that project's boards.
    values: dict[str, Any] = Field(default_factory=dict)
    credential_id: str | None = None


class OptionOut(BaseModel):
    value: str
    label: str


class OptionsResult(BaseModel):
    options: list[OptionOut]
    skipped: int = Field(
        default=0,
        description=(
            "Records dropped because they carried no value_key or label_key. "
            "Reported rather than swallowed: a silently short dropdown is the "
            "declarative tier's version of the unauthenticated-request problem."
        ),
    )
    truncated: bool = Field(
        default=False, description=f"True when the vendor returned more than {MAX_OPTIONS}."
    )


class ProbeResult(BaseModel):
    ok: bool
    detail: str = ""
    capabilities: dict[str, Any] | None = None
    # The declarative half (H4). A code-tier probe answers ok/detail and knows
    # nothing about records; a declarative one ran an actual operation, and the
    # records are the whole point — an author cannot tell a right `record_path`
    # from a wrong one without seeing what came back. All three are null for a
    # code-tier probe: additive and optional, so no existing caller breaks, but
    # the response *shape* did grow and pretending otherwise would make the
    # OpenAPI schema lie about it.
    status: int | None = Field(
        default=None, description="HTTP status of the probe request, when one was made."
    )
    sample_records: list[Any] | None = Field(
        default=None,
        description=(
            "Up to 5 records from the first page, size-capped. A trailing "
            '"...truncated" marker means the list was shortened.'
        ),
    )
    record_count_on_page: int | None = Field(
        default=None, description="How many records the first page actually yielded."
    )
    # Knowledge indexing 3.3: a vector store's `StoreProbe` — null for every
    # other family's probe. What decides whether a knowledge base can live there.
    reachable: bool | None = None
    authenticated: bool | None = None
    version: str | None = None
    round_trip: bool | None = Field(
        default=None,
        description="Created, wrote to, searched and removed a test collection.",
    )
    max_dims: int | None = None
    metrics: list[str] | None = None
    keyword: Literal["none", "filter", "scored"] | None = None
    hybrid: bool | None = None


def _synthesized(name: str, group: str) -> ExtensionManifest:
    """The minimal manifest for an implementation that declares none.

    It appears in the inventory rather than vanishing from it — an extension that
    predates the manifest is still installed and still usable, and hiding it
    would make the listing lie about what the instance has."""
    tiers = SUPPORTED_TIERS.get(group, frozenset({"code"}))
    return ExtensionManifest(
        name=name,
        display_name=name,
        tier="code" if "code" in tiers else next(iter(tiers)),
    )


def _capabilities(group: str, implementation: object) -> dict[str, Any] | None:
    if group == GROUP_VECTOR_STORES:
        capabilities = getattr(implementation, "capabilities", None)
        if capabilities is None:
            return None
        return {
            "native_hybrid": bool(getattr(capabilities, "native_hybrid", False)),
            "native_keyword": bool(getattr(capabilities, "native_keyword", False)),
            # F2: the optional Protocols a knowledge base's settings depend on —
            # surrounding text needs neighbours, `full_context` needs to read
            # every chunk back. Asked of the implementation, never its name.
            "neighbors": isinstance(implementation, NeighborSearchable),
            "full_context": isinstance(implementation, ChunkIterable),
            # Phase 7: a store with no `for_connection` is set up once, by the
            # deployment, and every connection reaches that one store. Not an
            # error, but a workspace choosing where its data goes should know.
            "per_connection": isinstance(implementation, ConnectionConfigurable),
            # ADR D3: whether it can read a collection Tamtree did not make.
            "attach": isinstance(implementation, AttachableCollections),
        }
    if group == GROUP_KNOWLEDGE_PROVIDERS:
        # F2: what a provider owns (ingest, sync, its own re-ranking), so the
        # page can say "Managed by …" and show only what applies.
        declared = getattr(implementation, "capabilities", None)
        dump = getattr(declared, "model_dump", None)
        return dict(dump()) if callable(dump) else None
    if group == GROUP_EMBEDDING_PROVIDERS:
        dim = getattr(implementation, "dim", None)
        return None if dim is None else {"dim": int(dim)}
    return None


def _code_extensions(
    deps: V1Deps, group: str, family: str, *, disabled: set[str]
) -> list[ExtensionOut]:
    items: list[ExtensionOut] = []
    for name, implementation in sorted(deps.registry.families(group).items()):
        plugin = deps.registry.provider_plugin(group, name)
        # A disabled plugin's extensions do not appear at all, exactly as
        # `GET /v1/node-types` treats its nodes — the switch means "not available
        # here", and offering one in a picker that then refuses to save is worse
        # than not offering it.
        if plugin is not None and plugin in disabled:
            continue
        declared = extension_manifest_of(implementation)
        items.append(
            ExtensionOut(
                name=name,
                family=family,
                tier=declared.tier if declared is not None else "code",
                manifest=declared or _synthesized(name, group),
                declared=declared is not None,
                capabilities=_capabilities(group, implementation),
                plugin=plugin,
            )
        )
    return items


async def _declarative_extensions(
    deps: V1Deps, group: str, family: str, workspace_id: str
) -> list[ExtensionOut]:
    rows = await declarative_extension_rows(deps.db, workspace_id, group)
    model = _DECLARATIVE_SPECS.get(group)
    items: list[ExtensionOut] = []
    for name, spec in rows.items():
        manifest = _synthesized(name, group).model_copy(update={"tier": "declarative"})
        if model is not None:
            manifest = model.model_validate(spec).extension_manifest()
        items.append(
            ExtensionOut(
                name=name,
                family=family,
                tier="declarative",
                manifest=manifest,
                declared=model is not None,
                plugin=None,
            )
        )
    return items


async def _family_extensions(
    deps: V1Deps, group: str, family: str, ctx: WorkspaceDep, *, disabled: set[str]
) -> list[ExtensionOut]:
    items = _code_extensions(deps, group, family, disabled=disabled)
    if group == GROUP_KNOWLEDGE_PROVIDERS:
        board = getattr(getattr(deps.registry, "host", None), "breakers", None)
        for item in items:
            item.health = (
                board.status(ctx.workspace_id, f"provider:{item.name}") if board else "healthy"
            )
    known = {item.name for item in items}
    # Code wins a name clash (D-G5), so a shadowed declarative row is not listed
    # twice under one name — the listing shows what would actually resolve.
    items += [
        item
        for item in await _declarative_extensions(deps, group, family, ctx.workspace_id)
        if item.name not in known
    ]
    return items


@extensions_router.get("/extensions")
async def list_extensions(
    ctx: WorkspaceDep, deps: DepsDep, family: str | None = None
) -> ExtensionPage:
    """Every extension in one family, both tiers, tier-labelled.

    Workspace-scoped: the declarative half comes from this workspace's rows, so
    another tenant's extensions are not listable here even by name.

    `family` omitted returns the union across every addressable family (an
    inventory view) — the per-family shape is unchanged either way."""
    disabled = await disabled_plugins(deps, ctx.workspace_id)
    items: list[ExtensionOut] = []
    if family is not None:
        group = family_group(family)
        items = await _family_extensions(deps, group, family, ctx, disabled=disabled)
    else:
        for name, group in _FAMILIES.items():
            items += await _family_extensions(deps, group, name, ctx, disabled=disabled)
    # `family` breaks ties for the union case, where two families can share an
    # extension name (e.g. `llm` under both `eval_judges` and `rerankers`) —
    # without it, the tiebreak falls back to dict-iteration order over a
    # frozenset, which is not stable across interpreter processes.
    return ExtensionPage(items=sorted(items, key=lambda item: (item.tier, item.name, item.family)))


@extensions_router.get("/extensions/scaffolds")
def list_scaffold_families() -> ScaffoldFamilyPage:
    """What `tamtree new` can scaffold: every family, both tiers, the exact command.

    A read-only inventory of the CLI's own capability matrix — nothing here is
    workspace data, and calling it scaffolds nothing. It exists because the
    studio's Develop tab is a documentation surface whose entire value is being
    accurate about `scaffold_extension.py`, and a hand-maintained copy of this
    matrix in the frontend would be wrong the first time a family gains a tier
    with nothing to catch it.

    Derived end to end: the families are `scaffold_extension.FAMILIES`, the tier
    support is `SUPPORTED_TIERS`, and every command string comes from the same
    `scaffold_command()` the CLI's own refusal hint is written with.
    """
    return ScaffoldFamilyPage(
        items=[
            ScaffoldFamilyOut(
                family=family,
                group=group,
                tiers=[_scaffold_tier(family, group, tier) for tier in TIERS],
            )
            for family, group in FAMILIES.items()
        ]
    )


async def _declarative_spec_or_none(deps: V1Deps, group: str, name: str, workspace_id: str) -> Any:
    """This workspace's declarative spec for `name`, validated, or `None`.

    Workspace-scoped by the same query the inventory uses, so another tenant's
    extension is invisible here even to someone who knows the exact name."""
    model = DECLARATIVE_SPEC_MODELS.get(group)
    rows = await declarative_extension_rows(deps.db, workspace_id, group)
    raw = rows.get(name)
    return None if model is None or raw is None else model.model_validate(raw)


async def _declarative_spec(
    deps: V1Deps, group: str, family: str, name: str, workspace_id: str
) -> Any:
    """As above, but a missing one is the probe's 404."""
    spec = await _declarative_spec_or_none(deps, group, name, workspace_id)
    if spec is None:
        raise ApiError(
            404,
            "not_found",
            f"{name!r} in family {family!r} does not offer a connection probe",
        )
    return spec


async def _resolve_probe_credential(
    deps: V1Deps, workspace_id: str, credential_id: str | None
) -> dict[str, str] | None:
    if not credential_id:
        return None
    host = deps.registry.host
    if host is None:
        raise ApiError(500, "internal", "this instance cannot resolve credentials")
    try:
        return await host.credential(workspace_id, credential_id)
    except KeyError as error:
        raise ApiError(
            422, "validation_error", f"credential {credential_id!r} not found"
        ) from error


def _needs_an_item(spec: Any) -> bool:
    """True when the spec's operation cannot be rendered without an input item."""
    from tamtree_plugin_sdk.templating import KNOWN_NAMESPACES, NAMESPACE_ITEM, placeholders

    operation = getattr(spec, "operation", None)
    if operation is None or not operation.per_item:
        return False
    return any(
        namespace == NAMESPACE_ITEM
        for text, where in operation.templated_strings()
        for namespace, _ in placeholders(text, where=where, namespaces=KNOWN_NAMESPACES)
    )


async def _probe_declarative(
    deps: V1Deps, group: str, family: str, name: str, body: ProbeRequest, workspace_id: str
) -> ProbeResult:
    """Probe a declarative extension by *running its operation*, one page (D-H3).

    The declarative author is the one who needs this most and had it least: a
    code author has a REPL, a debugger and `tamtree plugin test`, while this one
    has a URL template, a pagination mode and a `record_path` dot-path, and — until
    now — no way to see a response. They get `record_path` wrong on the first try
    essentially always, and it used to surface days later as a confusing ingest
    failure on somebody else's instance.
    """
    spec = await _declarative_spec(deps, group, family, name, workspace_id)
    # H8: a trigger's operation is its poll. Probing runs it and shows the
    # records; it does **not** fire the trigger, so testing never starts a run
    # and never advances the dedupe state or the watermark.
    operation = getattr(spec, "poll_or_action", None) or spec.operation
    credential = await _resolve_probe_credential(deps, workspace_id, body.credential_id)
    if operation.auth is not None and not credential:
        # G8's refusal, at the moment the author can still fix it: an `auth`
        # block with nothing bound would otherwise be sent unauthenticated and
        # come back as a 401 to work backwards from.
        raise ApiError(
            422,
            "validation_error",
            f"{name!r} authenticates, but no credential_id was supplied. Bind a "
            f"credential of type {[c.type for c in spec.credentials] or 'the source declares'}.",
        )
    outcome = await run_operation_once(
        operation,
        params=dict(body.config),
        credential=credential,
        item=body.item,
        block_private=Settings().egress_block_private_effective(),
    )
    if not outcome.ok and body.item is None and _needs_an_item(spec):
        # A per-item node's request is shaped by the item it runs for, so a probe
        # with no item cannot render it. Saying *that* is worth more than the
        # unresolved-placeholder message it would otherwise inherit.
        return ProbeResult(
            ok=False,
            detail=(
                "This node runs once per input item and its request references "
                "`{item.…}`, so testing it needs a sample item. Pin an upstream "
                "step's output and use ▶ Run from here to see it execute for real."
            ),
        )
    detail = outcome.detail or ""
    if outcome.ok and getattr(spec, "trigger", None) is not None:
        # Probe ≠ fire (H8). Someone testing a trigger has every reason to wonder
        # whether they just started a run, and the answer belongs in the reply
        # rather than in a doc they would have to go looking for.
        detail = (
            "This ran the poll and shows what it returned. It did not fire the "
            "trigger: no run was started, and neither the dedupe state nor the "
            "watermark moved."
        )
    return ProbeResult(
        ok=outcome.ok,
        detail=detail,
        status=outcome.status,
        sample_records=outcome.records,
        record_count_on_page=outcome.record_count_on_page,
    )


@extensions_router.post("/extensions/{family}/{name}/probe")
async def probe_extension(
    family: str, name: str, body: ProbeRequest, ctx: WorkspaceDep, deps: DepsDep
) -> ProbeResult:
    """Validate a candidate connection **before** it is saved.

    The generic replacement for the per-vendor probe routes. A probe on an
    extension that does not declare `supports_probe` is a **404, not a silent
    success**: a green tick from a connection that was never tested is worse than
    no tick at all. Egress applies as it does anywhere else — probing is a normal
    call, not a bypass.

    Both tiers answer here (H4). Registry first, then this workspace's
    declarative rows — the same order and the same "code wins" precedence as the
    resolution point (D-G5), so what you probe is what would actually run.
    """
    group = family_group(family)
    implementation = deps.registry.families(group).get(name)
    if implementation is None:
        return await _probe_declarative(deps, group, family, name, body, ctx.workspace_id)
    manifest = None if implementation is None else extension_manifest_of(implementation)
    if implementation is None or manifest is None or not manifest.supports_probe:
        raise ApiError(
            404,
            "not_found",
            f"{name!r} in family {family!r} does not offer a connection probe",
        )
    credential: dict[str, str] | None = None
    if body.credential_id:
        host = deps.registry.host
        if host is None:
            raise ApiError(500, "internal", "this instance cannot resolve credentials")
        try:
            credential = await host.credential(ctx.workspace_id, body.credential_id)
        except KeyError as error:
            raise ApiError(
                422, "validation_error", f"credential {body.credential_id!r} not found"
            ) from error
    if group == GROUP_VECTOR_STORES:
        # 3.1: a probe dials the candidate URL, so the egress guard applies
        # before it does, exactly as it will at save.
        from tamtree_server.store_egress import EgressPolicyError, guard_store_params

        try:
            await guard_store_params(dict(body.config))
        except EgressPolicyError as error:
            raise ApiError(422, "egress_blocked", str(error)) from error
    probe = getattr(implementation, "probe", None)
    if not callable(probe):  # pragma: no cover — refused at boot (`register`)
        raise ApiError(500, "internal", f"{name!r} declares supports_probe but has no probe()")
    result = await probe(dict(body.config), credential=credential)
    return ProbeResult.model_validate(result if isinstance(result, dict) else {"ok": bool(result)})


@extensions_router.get("/extensions/{family}/{name}/icon")
async def extension_icon(family: str, name: str, request: Request, deps: DepsDep) -> Response:
    """The brand icon an extension bundles, or a 404 when it declares none.

    Served from bytes validated once at plugin load, so this route never reads
    a file, never parses XML, and cannot serve something a boot would have
    refused. A 404 is the ordinary case, not an error: most extensions have no
    icon, and the palette reads one as "fall through to the next icon in the
    chain" rather than as a failure worth showing anybody.
    """
    group = family_group(family)
    icon = deps.registry.icon(group, name)
    if icon is None:
        raise ApiError(404, "not_found", f"{name!r} in family {family!r} declares no icon")

    # Content-addressed: the ETag changes exactly when the bytes do, so a
    # reinstalled plugin invalidates on its own without a URL to bump.
    etag = f'"{icon.digest}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(
        content=icon.svg,
        media_type="image/svg+xml",
        headers={"ETag": etag, "Cache-Control": "public, max-age=3600"},
    )


def _manifest_for(
    deps: V1Deps, group: str, name: str, declarative: Any
) -> ExtensionManifest | None:
    """The manifest for `name`, whichever tier provides it.

    Tier-blind on purpose (G9's rule): a *code* extension's declared manifest may
    carry `load_options` too, and an endpoint that only served the declarative
    tier would make the spec a second-class citizen of its own vocabulary.
    """
    implementation = deps.registry.families(group).get(name)
    if implementation is not None:
        return extension_manifest_of(implementation)
    return None if declarative is None else declarative.extension_manifest()


@extensions_router.post("/extensions/{family}/{name}/options/{param}")
async def load_param_options(
    family: str,
    name: str,
    param: str,
    body: OptionsRequest,
    ctx: WorkspaceDep,
    deps: DepsDep,
) -> OptionsResult:
    """Populate one param's dropdown by calling the vendor's own API (D-H4).

    Before this, dynamic options existed only as `load_options_method`, a string
    naming a loader compiled into the frontend bundle — so no third-party
    extension in either tier could have one, and every vendor list degraded to a
    text field labelled "Channel ID".

    Authz is the router's `require_workspace`: the config form is used by any
    member configuring a KB or source, which is the same level the corresponding
    save carries, and the same level G9's probe settled on. Egress applies
    (BC-H) — this executes an author-supplied spec at a user's request.
    """
    group = family_group(family)
    declarative = None
    if deps.registry.families(group).get(name) is None:
        declarative = await _declarative_spec_or_none(deps, group, name, ctx.workspace_id)
    manifest = _manifest_for(deps, group, name, declarative)
    field = next((p for p in manifest.params if p.name == param), None) if manifest else None
    if field is None or field.load_options is None:
        # Also the answer for another workspace's extension: not found is not
        # found, and knowing the exact name buys nothing.
        raise ApiError(
            404,
            "not_found",
            f"param {param!r} of {name!r} does not load its options dynamically",
        )
    spec = field.load_options
    credential = await _resolve_probe_credential(deps, ctx.workspace_id, body.credential_id)
    outcome = await run_operation_once(
        spec.operation,
        params=dict(body.values),
        credential=credential,
        block_private=Settings().egress_block_private_effective(),
        limit=MAX_OPTIONS,
        sample=False,
    )
    if not outcome.ok:
        # An errored fetch must never look like an empty list — an empty dropdown
        # reads as "the vendor has none", which sends the author looking in
        # entirely the wrong place.
        raise ApiError(422, "validation_error", outcome.detail or "could not load options")
    options: list[OptionOut] = []
    skipped = 0
    for record in outcome.records[:MAX_OPTIONS]:
        value = record.get(spec.value_key) if isinstance(record, dict) else None
        label = record.get(spec.label_key) if isinstance(record, dict) else None
        if value is None or label is None:
            skipped += 1
            continue
        options.append(OptionOut(value=str(value), label=str(label)))
    return OptionsResult(
        options=options, skipped=skipped, truncated=len(outcome.records) > MAX_OPTIONS
    )
