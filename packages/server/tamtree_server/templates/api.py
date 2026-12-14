"""Template packages — the studio import/export surface.

- `GET /api/flows/{flow_id}/export` streams the flow's dependency closure as
  a template zip (secret-scanned before a byte leaves the workspace).
- `POST /api/templates/inspect` runs the fail-fast half of the import pipeline
  (manifest + plugin validation, secret scan, security summary, requirement
  slots) without writing anything — the wizard's mapping step reads this.
- `POST /api/templates/import` re-verifies and installs everything as drafts
  in one transaction, with the importer's credential/model bindings; async
  skill scans dispatch post-commit.
- `GET /api/templates/gallery` lists the packaged examples shipped with the
  instance (`examples/templates/`); import accepts `gallery: <name>`.

Packages travel as base64 in JSON bodies (they are small — 5 MB cap) or by
URL (fetched through the SSRF-safe client). Route minimums live in the
authz matrix (editor; gallery viewer).
"""

import base64
import binascii
import io
import json
import logging
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import yaml
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import WorkspaceObjectStore
from tamtree_kernel import TemplateCatalog, TemplateManifest, TemplateRequires, WorkspaceContext
from tamtree_kernel.flowdef import FlowDefinition
from tamtree_plugin_sdk import SafeHttpClient
from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES, GROUP_NODES

from tamtree_server.audit.writer import _actor_user_id, record_audit
from tamtree_server.auth.authz import AuthzDep
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.settings import Settings
from tamtree_server.skills.api import _dispatch_skill_scan
from tamtree_server.templates.bases import record_flow_bases
from tamtree_server.templates.catalog import (
    DerivedCatalog,
    Shape,
    derive_catalog,
    extract_shape,
)
from tamtree_server.templates.collisions import (
    Collision,
    detect_collisions,
    resolve_dispositions,
)
from tamtree_server.templates.export import export_flow_package
from tamtree_server.templates.install import install_template_package
from tamtree_server.templates.package_io import (
    MANIFEST_PATH,
    MAX_PACKAGE_BYTES,
    InstallResult,
    PackageGrants,
    TemplateError,
    TemplatePackage,
    check_plugin_requirements,
    derive_package_grants,
    lint_external_slot_refs,
    package_to_zip,
    parse_package_zip,
    scan_package_for_secrets,
    unsatisfied_plugin_requirement,
)
from tamtree_server.templates.registry import (
    MAX_INDEX_BYTES,
    IndexResult,
    PackageVerificationError,
    RegistryConfig,
    RegistryEntry,
    fetch_package,
    find_entry,
    load_index,
    read_registry_config,
    write_registry_config,
)
from tamtree_server.templates.seed import default_examples_dir
from tamtree_server.templates.workspace_templates import (
    WorkspaceTemplateRow,
    delete_workspace_template,
    find_workspace_template_by_name,
    find_workspace_template_by_slug,
    list_workspace_templates,
    merged_catalog,
    publish_workspace_template,
    template_slug,
)
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

__all__ = ["gallery_dir", "templates_router"]

logger = logging.getLogger(__name__)

templates_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])


def _api_error(error: TemplateError) -> ApiError:
    status = {"not_found": 404, "resource_exists": 409, "forbidden": 403}.get(error.code, 422)
    # `disposition_invalid` is a 422 by the fallback — the body is well-formed
    # but describes a workspace state that no longer holds, which is exactly
    # what "unprocessable" means and what tells the wizard to re-inspect.
    return ApiError(status, error.code, error.message, detail=error.detail)


# -- schemas ------------------------------------------------------------------


class PackageSource(BaseModel):
    """Exactly one of: inline package bytes, a URL, a gallery entry, a template
    this workspace published (by its catalog slug), or an entry in the
    signed registry index (by its immutable `id`).

    `registry` is not a synonym for `url`. A URL import is an unattested fetch
    whose whole story is the wizard's security summary ("no tier"); a
    registry import resolves the id in the verified index and checks the bytes
    against the digest that index attests to."""

    data_base64: str | None = None
    url: str | None = None
    gallery: str | None = None
    workspace: str | None = None
    registry: str | None = None


class InspectRequest(PackageSource):
    # "promote" re-deploys a workflow — flows collide
    # and offer `update`, and earlier slot bindings come back pre-filled.
    mode: Literal["install", "promote"] = "install"


class DispositionIn(BaseModel):
    """What to do about one collision `inspect` reported."""

    action: str = "rename"  # "rename" | "reuse" | "update" (promote mode)
    name: str | None = None  # rename only; defaults to the suggested name
    target_id: str | None = None  # reuse/update; must be the colliding resource
    apply_delta: bool = False  # agents only — also attach what it is missing


class ImportRequest(PackageSource):
    credentials: dict[str, str] = Field(default_factory=dict)  # slot -> credential id
    models: dict[str, str] = Field(default_factory=dict)  # slot -> model profile id
    # Keyed `"{kind}:{package_name}"`, the keys `inspect` returned. A
    # collision left unanswered **renames** — where it used to fail the whole
    # install with `resource_exists`. Strictly more permissive, so no existing
    # caller breaks.
    dispositions: dict[str, DispositionIn] = Field(default_factory=dict)
    # Required when the derived grants summary is non-empty. Additive and
    # defaulted false, so a package that reaches nothing installs exactly as
    # before — but one that will call a vendor with your credential does not
    # install without someone saying so.
    acknowledged_grants: bool = False
    # See `InspectRequest.mode`. An unanswered collision
    # that offers `update` updates in this mode, and only in this mode.
    mode: Literal["install", "promote"] = "install"


class ResourceSummary(BaseModel):
    kind: str
    name: str
    display_name: str
    #: An EvalSuite's case count — the catalog's
    #: "Tests: <suite> · N cases". Null for every other kind.
    test_cases: int | None = None


def _resource_summaries(package: TemplatePackage) -> list[ResourceSummary]:
    return [
        ResourceSummary(
            kind=resource.kind,
            name=resource.metadata.name,
            display_name=resource.metadata.display_name or resource.metadata.name,
            test_cases=(
                len(resource.spec.get("cases") or []) if resource.kind == "EvalSuite" else None
            ),
        )
        for _, resource in package.resources
    ]


class SecuritySummary(BaseModel):
    """What the importer confirms before installing (its security pass)."""

    skills_scanned_async: list[str]  # names — quarantine machinery re-scans them
    code_nodes: list[str]  # "flow-slug/node-id" — flagged for explicit review
    tools_expected: list[str]  # environment-bound; the importer reconnects
    policies_installed_as_advisory: list[str]


class CredentialSlotOut(BaseModel):
    slot: str
    type: str


class ModelSlotOut(BaseModel):
    slot: str
    capability: str


class PluginRequirementOut(BaseModel):
    name: str
    contracts: dict[str, str]


class GrantEndpointOut(BaseModel):
    host: str
    resources: list[str]
    user_supplied: bool = Field(
        default=False,
        description=(
            "True when the host is a `{param.…}` template the installer fills in later, "
            "rather than a fixed address. Shown rather than hidden: 'this package sends "
            "your data somewhere you will type in' is a trust fact, not an unknown."
        ),
    )


class GrantCredentialOut(BaseModel):
    type: str
    resources: list[str]


class GrantAdditionOut(BaseModel):
    kind: str
    name: str
    version: int


class GrantsOut(BaseModel):
    """What installing this package lets it do.

    Derived server-side from the package's *validated* specs — the same objects
    the runtime executes — never from anything the publisher wrote in prose. A
    package cannot understate its own reach because it is not asked to state it.
    """

    endpoints: list[GrantEndpointOut] = Field(default_factory=list)
    credentials: list[GrantCredentialOut] = Field(default_factory=list)
    adds: list[GrantAdditionOut] = Field(default_factory=list)
    settings: list[str] = Field(default_factory=list)


class AgentDeltaOut(BaseModel):
    """What reusing this agent would not bring with it."""

    missing_skills: list[str] = Field(default_factory=list)
    missing_policies: list[str] = Field(default_factory=list)
    persona_conflict: bool = False
    verdict: str  # empty | additive | conflicting


class CollisionOut(BaseModel):
    """One package resource whose name is already taken here."""

    kind: str  # snake_case: agent | skill | persona | policy | knowledge_base
    package_name: str
    existing_id: str
    existing_name: str
    match: str  # exact | normalized
    reuse: str  # preferred | offered | gated | blocked | unavailable
    reuse_blocked_reason: str | None = None
    delta: AgentDeltaOut | None = None  # agents only
    suggested_name: str
    # True when promote mode offers to write the
    # package's version onto this resource; it is then the default answer.
    update: bool = False


class SourceOut(BaseModel):
    """`metadata.source` as the wizard shows it."""

    instance: str | None
    flow_id: str
    version: int | None
    content_sha: str


class BindingsOut(BaseModel):
    """The slot bindings the latest earlier install of this package chose,
    filtered to targets that still exist with the right type."""

    credentials: dict[str, str] = Field(default_factory=dict)
    models: dict[str, str] = Field(default_factory=dict)


class AppRequirementOut(BaseModel):
    slug: str
    versions: list[int]
    present: bool  # deployed here at every pinned version


class InspectResponse(BaseModel):
    name: str
    version: str
    description: str
    resources: list[ResourceSummary]
    credentials: list[CredentialSlotOut]
    models: list[ModelSlotOut]
    plugins: list[PluginRequirementOut]
    security: SecuritySummary
    grants: GrantsOut = Field(
        default_factory=GrantsOut,
        description=(
            "What the package will be able to do once installed. Empty for a "
            "pure-content package, which then needs no confirmation step."
        ),
    )
    source: SourceOut | None = None
    previous_bindings: BindingsOut = Field(default_factory=BindingsOut)
    apps: list[AppRequirementOut] = Field(default_factory=list)
    collisions: list[CollisionOut] = Field(
        default_factory=list,
        description=(
            "Package resources whose names are already taken in this workspace. "
            "Empty for the common case, which is why the wizard's Names step is skipped "
            "entirely when it is."
        ),
    )


class ChecklistItemOut(BaseModel):
    """One line of the post-import checklist: what is still left to do
    before the imported workflow works here. `done` items are reassurance —
    the thing the user would otherwise go and check."""

    kind: (
        str  # slots | publish | triggers | webhook | knowledge | tools | packages | evals | assets
    )
    title: str
    detail: str = ""
    done: bool = False
    flow_id: str | None = None


class ImportResponse(BaseModel):
    install_id: str
    flows: dict[str, str]
    agents: dict[str, str]
    skills: dict[str, str]
    personas: dict[str, str]
    knowledge_bases: dict[str, str]
    policies: dict[str, str]
    # workflow-promote: `"{kind}:{slug}"` for each resource this install wrote
    # a new draft or version onto rather than creating.
    updated: list[str] = Field(default_factory=list)
    eval_suites: dict[str, str] = Field(default_factory=dict)
    # Flow slug -> its first shipped test case, for the
    # editor link (`?case=`).
    test_cases: dict[str, str] = Field(default_factory=dict)
    assets: dict[str, str] = Field(default_factory=dict)
    checklist: list[ChecklistItemOut] = Field(default_factory=list)


class InstallSummaryOut(BaseModel):
    id: str
    package_name: str
    package_version: str
    source_kind: str
    source_ref: str | None
    # The *name* (LEFT JOIN users), not the id — `studio.py`'s
    # `published_by`/`published_by_name` pair is this API surface's actual
    # convention for a `_by` field (the uuid) vs. its resolved display form;
    # this route only ever needs the display form, so it skips the uuid twin
    # rather than carrying a field nothing reads. `None` for an api-key/
    # system import or a since-deleted user, same as `record_audit`'s own
    # actor resolution.
    imported_by_name: str | None
    created_at: datetime
    resource_count: int


class InstallResourceOut(BaseModel):
    kind: str
    slug: str
    resource_id: str
    # `None` whenever `exists` is `False` (tombstone) *or* the kind is one
    # this server build has no display-name join for — the two are otherwise
    # indistinguishable here, which is why `exists` is computed from whether
    # the kind is *recognized* (see `_resolve_display_names`), not merely
    # from whether a name was found.
    display_name: str | None
    exists: bool


class InstallDetailOut(InstallSummaryOut):
    resources: list[InstallResourceOut]


class InstallListOut(BaseModel):
    items: list[InstallSummaryOut]


class OriginOut(BaseModel):
    install_id: str
    package_name: str
    package_version: str
    slug: str
    imported_at: datetime


class GalleryEntry(BaseModel):
    name: str
    version: str
    description: str


class GalleryPage(BaseModel):
    items: list[GalleryEntry]


# -- The catalog endpoint --------------------------------------------------


class McpSlotOut(BaseModel):
    slot: str
    description: str
    tools: list[str]


class KnowledgeSlotOut(BaseModel):
    slot: str
    description: str
    embedder: str | None


class CatalogRequiresOut(BaseModel):
    """Mirrors `TemplateRequires` (the catalog entry's `requires`) — drives
    readiness locally; `tools` is informational and never blocks."""

    credentials: list[CredentialSlotOut]
    models: list[ModelSlotOut]
    plugins: list[PluginRequirementOut]
    mcp: list[McpSlotOut]
    knowledge: list[KnowledgeSlotOut]


class MissingOut(BaseModel):
    kind: str  # "credentials" | "models" | "plugins" | "mcp" | "knowledge"
    detail: str


class ShapeNodeOut(BaseModel):
    i: int
    k: str
    g: str | None


class ShapeOut(BaseModel):
    kind: str  # "pipeline" | "crew"
    nodes: list[ShapeNodeOut]
    edges: list[tuple[int, int]]
    truncated: bool


class CatalogAuthorOut(BaseModel):
    name: str
    url: str | None
    #: The domain a **verified publisher** proved, straight off the
    #: signed index. `None` on every local tier and on any community entry —
    #: which is what lets the detail page say "Verified publisher · acme.com"
    #: only where that sentence is attested rather than merely claimed.
    verified_domain: str | None = None


class CatalogStatsOut(BaseModel):
    """Download stats, registry tiers only — a bundled or workspace template has no
    downloads to report, and `None` is how the card knows to render nothing
    rather than a zero."""

    downloads: int | None = None
    downloads_90d: int | None = None
    votes: int | None = None
    vote_score: float | None = None
    measured_at: str | None = None


class CatalogEntry(BaseModel):
    """A catalog entry, projected from a local (bundled)
    source — `trust` is always `official` and `stats` always `None` for
    a local source; a registry fills the same shape from a signed index."""

    id: str  # "official/<name>" — source-scoped, matches the detail route
    name: str
    version: str
    title: str
    description: str
    summary: str
    category: str
    integrations: list[str]
    primitives: list[str]
    tags: list[str]
    author: CatalogAuthorOut
    license: str | None
    homepage: str | None
    trust: str
    requires: CatalogRequiresOut
    readiness: str  # "ready" | "needs-setup" | "blocked"
    missing: list[MissingOut]
    shape: ShapeOut | None
    setup_minutes: int
    package_url: str  # internal reference (gallery slug), never fetched by the client
    #  widened this from `None`: registry tiers carry stats, local
    # tiers still never do.
    stats: CatalogStatsOut | None = None
    # workspace tier only. `None` on every other tier — a bundled template
    # has an author rather than a publisher, and no row to unpublish.
    #
    # `published_by` is what gates the card's `Manage` action (its
    # publisher and admins, nobody else). `template_id` is the `templates` row
    # the unpublish route takes: this model's own `id` is the display form
    # (`workspace/<slug>`) that the detail route uses, and the two are not
    # interchangeable.
    published_by: str | None = None
    template_id: str | None = None
    # `published_at` drives the "New" rule (a template with too few
    # downloads to show a number, published inside 60 days, reads "New") and
    # the workspace tier's "Published by Priya · 3 weeks ago"; `updated_at` is
    # the detail hero's "updated 9 days ago". Both are `None` on the bundled
    # tier, which ships with the image and has no publication event of its own.
    published_at: str | None = None
    updated_at: str | None = None
    #: Where "Vote on tamtree.dev" points, when the index publishes it. Never
    #: derived from the registry origin — see `RegistryEntry.vote_url`.
    vote_url: str | None = None


class CatalogFederationOut(BaseModel):
    """The catalog's degraded states as a value the frontend switches on, rather
    than something it infers from an empty list. "Off" and "empty" are
    different pages and the user is owed the difference."""

    enabled: bool
    # "ok" | "stale" | "unreachable" | "unverified" | "disabled"
    state: str
    #: Only on "stale" — how old the cache being rendered is ("as of 2 days ago").
    age_seconds: int | None = None
    generated_at: str | None = None


class CatalogPage(BaseModel):
    items: list[CatalogEntry]
    federation: CatalogFederationOut = CatalogFederationOut(enabled=False, state="disabled")


class TemplateDetailOut(CatalogEntry):
    resources: list[ResourceSummary]
    readme: str


# -- package acquisition ------------------------------------------------------


def gallery_dir() -> Path:
    return default_examples_dir() / "templates"


def _load_gallery_package(name: str) -> bytes:
    """Zip up one packaged example directory on the fly."""
    root = gallery_dir()
    directory = (root / name).resolve()
    if (
        not str(directory).startswith(str(root.resolve()))
        or not (directory / MANIFEST_PATH).is_file()
    ):
        raise ApiError(404, "not_found", f"gallery template {name!r} not found")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(directory.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(directory).as_posix())
    return buffer.getvalue()


async def _fetch_url(url: str) -> bytes:
    """Fetch a package over HTTPS through the SSRF-safe client (rules:
    scheme allowlist, private/link-local address refusal)."""
    if not url.startswith("https://"):
        raise ApiError(422, "validation_error", "template URLs must be https")
    try:
        async with SafeHttpClient(max_response_bytes=MAX_PACKAGE_BYTES) as client:
            response = await client.get(url)
    except Exception as error:  # the client raises on unsafe/failed fetches
        raise ApiError(422, "fetch_failed", f"could not fetch the template: {error}") from error
    if response.status_code != 200:
        raise ApiError(422, "fetch_failed", f"template URL answered {response.status_code}")
    return bytes(response.content)


async def _load_workspace_package(slug: str, ctx: WorkspaceContext, deps: V1Deps) -> bytes:
    """The stored zip behind a published catalog entry.

    The slug is resolved inside the caller's RLS scope and the object key is
    read off the row rather than rebuilt from the slug, so this can only ever
    reach a package the caller's own workspace published. Cross-workspace
    installation is a Wave C question (federation), not a query with a
    different `workspace_id`.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await find_workspace_template_by_slug(conn, slug)
    if row is None:
        raise ApiError(404, "not_found", f"published template {slug!r} not found")
    store = _publish_store(deps, ctx.workspace_id)
    data = await store.get_bytes(row.package_key)
    if data is None:
        # A row whose object is gone: possible only if the store lost it, and
        # a 404 is the honest answer — there is nothing to install.
        raise ApiError(404, "not_found", f"the package for {slug!r} is no longer stored")
    return data


async def _load_registry_package(
    entry_id: str, request: Request, ctx: WorkspaceContext, deps: V1Deps
) -> bytes:
    """The package behind a federated catalog entry, proven against the
    signed index before a single byte of it is parsed.

     the chain is **index signature → entry digest → downloaded bytes**.
     built the first link; this is the second and third, and it is why the
    vendor and community tiers can offer an `Install` button at all. The index
    is re-loaded rather than trusted from the client: it is cached for the hour
    so this is normally free, and the entry id the browser sent decides
    *nothing* on its own — it only selects a row out of content this instance
    verified for itself.

    The gate is re-checked here too. A workspace that has turned the community
    catalog off must not be installable from it by anyone who kept a tab open.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        result, config = await _load_federated(request, conn)
    if not config.enabled or result is None:
        raise ApiError(
            422, "federation_disabled", "the community catalog is turned off for this workspace"
        )
    if result.state == "unverified":
        raise ApiError(
            422,
            "index_unverified",
            "the community catalog didn't pass its signature check, so nothing was installed",
        )
    entry = find_entry(result, entry_id)
    if entry is None:
        raise ApiError(404, "not_found", f"no catalog entry {entry_id!r} in the registry index")
    # The same seam the index fetch uses, so a test drives both halves
    # of the chain through one factory and the package fetch is as observable
    # as the index fetch is.
    factory = getattr(request.app.state, "registry_http_client_factory", None) or (
        lambda: SafeHttpClient(max_response_bytes=MAX_PACKAGE_BYTES)
    )
    client = factory()
    try:
        return await fetch_package(entry=entry, client=client)
    except PackageVerificationError as error:
        raise ApiError(422, "package_unverified", str(error)) from error
    finally:
        await client.aclose()


async def _acquire(
    source: PackageSource, ctx: WorkspaceContext, deps: V1Deps, request: Request
) -> TemplatePackage:
    provided = [
        value
        for value in (
            source.data_base64,
            source.url,
            source.gallery,
            source.workspace,
            source.registry,
        )
        if value is not None
    ]
    if len(provided) != 1:
        raise ApiError(
            422,
            "validation_error",
            "provide exactly one of data_base64, url, gallery, workspace, or registry",
        )
    if source.data_base64 is not None:
        try:
            data = base64.b64decode(source.data_base64, validate=True)
        except (binascii.Error, ValueError) as error:
            raise ApiError(422, "validation_error", "data_base64 is not valid base64") from error
    elif source.url is not None:
        data = await _fetch_url(source.url)
    elif source.gallery is not None:
        data = _load_gallery_package(str(source.gallery))
    elif source.registry is not None:
        data = await _load_registry_package(str(source.registry), request, ctx, deps)
    else:
        data = await _load_workspace_package(str(source.workspace), ctx, deps)
    try:
        return parse_package_zip(data)
    except TemplateError as error:
        raise _api_error(error) from error


# -- Readiness — read the workspace's state once per request, never
# once per template. ------------------------------------------------------


@dataclass
class _ReadinessInputs:
    credential_types: set[str]
    model_modalities: set[str]  # "chat" | "embedding" | "rerank" — no finer capability is stored
    has_knowledge_base: bool
    # healthy MCP server id -> its approved tool names
    mcp_tools_by_server: dict[str, set[str]]


async def _readiness_inputs(conn: AsyncConnection, workspace_id: str) -> _ReadinessInputs:
    credential_rows = await conn.execute(
        text("SELECT DISTINCT type FROM credentials WHERE workspace_id = :ws"),
        {"ws": workspace_id},
    )
    model_rows = await conn.execute(
        text("SELECT DISTINCT modality FROM model_profiles WHERE workspace_id = :ws"),
        {"ws": workspace_id},
    )
    kb_row = (
        await conn.execute(
            text("SELECT 1 FROM knowledge_bases WHERE workspace_id = :ws LIMIT 1"),
            {"ws": workspace_id},
        )
    ).first()
    mcp_rows = await conn.execute(
        text(
            "SELECT s.id AS server_id, t.mcp_tool_name FROM mcp_servers s"
            " LEFT JOIN tools t ON t.mcp_server_id = s.id AND t.review_status = 'approved'"
            " WHERE s.workspace_id = :ws AND s.status = 'healthy'"
        ),
        {"ws": workspace_id},
    )
    mcp_tools_by_server: dict[str, set[str]] = {}
    for row in mcp_rows:
        bucket = mcp_tools_by_server.setdefault(str(row.server_id), set())
        if row.mcp_tool_name:
            bucket.add(row.mcp_tool_name)
    return _ReadinessInputs(
        credential_types={row.type for row in credential_rows},
        model_modalities={row.modality for row in model_rows},
        has_knowledge_base=kb_row is not None,
        mcp_tools_by_server=mcp_tools_by_server,
    )


def _compute_readiness(
    requires: Any, loaded_plugins: dict[str, Any], inputs: _ReadinessInputs
) -> tuple[str, list[MissingOut]]:
    missing: list[MissingOut] = []
    blocked = False

    for slot in requires.credentials:
        if slot.type not in inputs.credential_types:
            missing.append(
                MissingOut(kind="credentials", detail=f"needs a {slot.type!r} credential")
            )
    for slot in requires.models:
        # No workspace state distinguishes "chat" from "chat+tools" (the gap,
        # noted in the model-split tracker) — match on the leading modality only.
        modality = slot.capability.split("+", 1)[0]
        if modality not in inputs.model_modalities:
            missing.append(
                MissingOut(
                    kind="models", detail=f"needs a model with {slot.capability!r} capability"
                )
            )
    for requirement in requires.plugins:
        reason = unsatisfied_plugin_requirement(requirement, loaded_plugins)
        if reason is not None:
            blocked = True
            missing.append(MissingOut(kind="plugins", detail=reason))
    for slot in requires.mcp:
        wanted = set(slot.tools)
        # "the server is connected", not "the template runs unattended" (the catalog's
        # v2 note) — an MCP tool still gates behind HIL approval separately.
        satisfied = any(wanted <= tools for tools in inputs.mcp_tools_by_server.values())
        if not satisfied:
            missing.append(
                MissingOut(kind="mcp", detail=f"needs the MCP server providing {slot.slot!r}")
            )
    for slot in requires.knowledge:
        if not inputs.has_knowledge_base:
            missing.append(
                MissingOut(kind="knowledge", detail=f"needs a knowledge base for {slot.slot!r}")
            )

    if blocked:
        return "blocked", missing
    if missing:
        return "needs-setup", missing
    return "ready", missing


def _requires_out(requires: Any) -> CatalogRequiresOut:
    return CatalogRequiresOut(
        credentials=[CredentialSlotOut(slot=s.slot, type=s.type) for s in requires.credentials],
        models=[ModelSlotOut(slot=s.slot, capability=s.capability) for s in requires.models],
        plugins=[
            PluginRequirementOut(name=p.name, contracts=dict(p.contracts)) for p in requires.plugins
        ],
        mcp=[
            McpSlotOut(slot=s.slot, description=s.description, tools=list(s.tools))
            for s in requires.mcp
        ],
        knowledge=[
            KnowledgeSlotOut(slot=s.slot, description=s.description, embedder=s.embedder)
            for s in requires.knowledge
        ],
    )


def _shape_out(shape: Shape | None) -> ShapeOut | None:
    if shape is None:
        return None
    return ShapeOut(
        kind=shape.kind,
        nodes=[ShapeNodeOut(i=n.i, k=n.k, g=n.g) for n in shape.nodes],
        edges=list(shape.edges),
        truncated=shape.truncated,
    )


def _iso(value: Any) -> str | None:
    """A timestamp as the wire string `CatalogEntry` carries.

    The field is typed `str` rather than `datetime` because the federated half
    of the same field arrives as a string out of a JSON index — one
    type on the wire beats two shapes the frontend has to tell apart.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _workspace_catalog_entry(
    row: WorkspaceTemplateRow, *, readiness: str, missing: list[MissingOut]
) -> CatalogEntry:
    """A published row, as a catalog entry.

    Built from the stored `catalog`/`shape` columns rather than by re-deriving
    from the package — that is what those columns are for, and it keeps the
    catalog wall from fetching every published zip out of the object store to
    render a card.
    """
    catalog = row.catalog or {}
    manifest = TemplateManifest.model_validate(row.manifest)
    meta = manifest.metadata
    author = catalog.get("author") or {}
    return CatalogEntry(
        id=f"workspace/{row.slug}",
        name=row.name,
        version=row.version,
        title=catalog.get("title") or meta.name,
        description=meta.description,
        summary=catalog.get("summary") or meta.description,
        category=catalog.get("category") or "uncategorised",
        integrations=list(catalog.get("integrations") or []),
        primitives=list(catalog.get("primitives") or []),
        tags=list(catalog.get("tags") or []),
        author=CatalogAuthorOut(name=author.get("name") or "Unknown author", url=author.get("url")),
        # `metadata` wins for both fields, on every tier.
        license=meta.license or catalog.get("license"),
        homepage=meta.homepage or catalog.get("homepage"),
        trust="workspace",
        requires=_requires_out(manifest.spec.requires),
        readiness=readiness,
        missing=missing,
        shape=ShapeOut.model_validate(row.shape) if row.shape else None,
        setup_minutes=catalog.get("setup_minutes") or 3,
        package_url=row.slug,
        # Local tiers show no stats. A workspace template shows
        # "Published by Priya · 3 weeks ago" instead, which is the socially
        # useful signal at this scale — hence the timestamps below.
        stats=None,
        published_by=row.published_by,
        template_id=row.id,
        published_at=_iso(row.published_at),
        updated_at=_iso(row.updated_at),
    )


def _shape_payload(shape: Shape | None) -> dict[str, Any] | None:
    """The stored form of a shape: the same projection the catalog serves, so
    a published row renders without re-deriving anything from the package."""
    out = _shape_out(shape)
    return out.model_dump() if out is not None else None


def _primary_flow_shape(package: TemplatePackage, manifests: dict[str, Any]) -> Shape | None:
    """The flow marked `metadata.catalog.primary_flow` if present, else
    the first resource of kind `Flow` — `None` for a package with no flow
    (a pure knowledge/skill package still renders a card, just no mini-canvas)."""
    flows = package.by_kind("Flow")
    if not flows:
        return None
    primary_name = None
    catalog = package.manifest.metadata.catalog
    if catalog is not None:
        primary_name = getattr(catalog, "primary_flow", None)
    chosen = flows[0]
    if primary_name is not None:
        for flow in flows:
            if flow.metadata.name == primary_name:
                chosen = flow
                break
    definition = FlowDefinition.model_validate(chosen.spec)
    return extract_shape(definition, manifests)


def _catalog_entry(
    package: TemplatePackage,
    *,
    source: str,
    readiness: str,
    missing: list[MissingOut],
    shape: Shape | None,
) -> CatalogEntry:
    meta = package.manifest.metadata
    requires = package.manifest.spec.requires
    derived: DerivedCatalog = derive_catalog(package.manifest, package.resources)
    catalog = meta.catalog

    def pick(field: str, fallback: Any) -> Any:
        value = getattr(catalog, field, None) if catalog is not None else None
        return value if value is not None else fallback

    title = pick("title", derived.title)
    category = pick("category", derived.category)
    integrations = (
        catalog.integrations
        if catalog is not None and catalog.integrations
        else derived.integrations
    )
    primitives = (
        catalog.primitives if catalog is not None and catalog.primitives else derived.primitives
    )
    tags = list(catalog.tags) if catalog is not None else []
    summary = pick("summary", derived.summary) or meta.description
    setup_minutes = pick("setup_minutes", derived.setup_minutes)
    author_name = derived.author_name
    author_url = None
    if catalog is not None and catalog.author is not None:
        author_name = catalog.author.name
        author_url = catalog.author.url
    # (2026-09-16): **`metadata.license` wins.** The field is the one the
    # plugin manifest and the license-audit gate already use, so one field
    # stays authoritative across both package families; `catalog.license` is
    # deprecated and read only when the is absent, so existing packages keep
    # rendering. The catalog block should never have redeclared it.
    # The same precedence applies to federated entries, or one package renders
    # two ways depending on the tier it arrived through.
    license_ = (
        meta.license
        if meta.license is not None
        else (catalog.license if catalog is not None else None)
    )
    # Extended to `homepage` (owner, 2026-09-16): the same rule, so
    # there is one precedence to explain rather than two. The design named both
    # fields; the license half was decided first and this half followed once
    # the inconsistency had to be rendered on a page. A package that sets both
    # now shows the field; one that sets only `catalog.homepage` is
    # unaffected.
    homepage = (
        meta.homepage
        if meta.homepage is not None
        else (catalog.homepage if catalog is not None else None)
    )

    return CatalogEntry(
        id=f"{source}/{meta.name}",
        name=meta.name,
        version=meta.version,
        title=title,
        description=meta.description,
        summary=summary,
        category=category,
        integrations=list(integrations),
        primitives=list(primitives),
        tags=tags,
        author=CatalogAuthorOut(name=author_name, url=author_url),
        license=license_,
        homepage=homepage,
        trust="official",
        requires=_requires_out(requires),
        readiness=readiness,
        missing=missing,
        shape=_shape_out(shape),
        setup_minutes=setup_minutes,
        package_url=meta.name,
        stats=None,
    )


def _registry_catalog_entry(
    entry: RegistryEntry, *, readiness: str, missing: list[MissingOut], requires: Any
) -> CatalogEntry:
    """Project one signed index entry into the same `CatalogEntry` the local
    tiers use ("one type to render").

    **`trust` comes off the signed index, never off the package.** That is the
    whole trust model in one line: a manifest's `metadata.publisher` is a
    self-declared string in a YAML file, so it is display attribution only, and
    what an entry is *entitled* to claim is attested by the signature over the
    index it arrived in.
    """
    publisher = entry.publisher
    author_name = publisher.name if publisher is not None else "Unknown author"
    author_url = publisher.url if publisher is not None else None
    # The verified domain is a `vendor` claim and only a `vendor` claim. A
    # community entry may carry a publisher block — anyone can write one — and
    # rendering "Verified publisher · …" off it would hand the weakest tier the
    # strongest sentence on the page.
    verified_domain = (
        publisher.verified_domain if publisher is not None and entry.trust == "vendor" else None
    )
    stats = (
        CatalogStatsOut(**entry.stats.model_dump(exclude_none=False))
        if entry.stats is not None
        else None
    )
    return CatalogEntry(
        id=entry.id,
        name=entry.name,
        version=entry.version,
        title=entry.title,
        description=entry.description,
        summary=entry.summary or entry.description,
        category=entry.category,
        integrations=list(entry.integrations),
        primitives=list(entry.primitives),
        tags=list(entry.tags),
        author=CatalogAuthorOut(name=author_name, url=author_url, verified_domain=verified_domain),
        license=entry.license,
        homepage=entry.homepage,
        trust=entry.trust,
        requires=_requires_out(requires),
        readiness=readiness,
        missing=missing,
        shape=_shape_out_from_dict(entry.shape),
        setup_minutes=entry.setup_minutes,
        # The registry's own URL. The client never fetches it — install goes
        # through the wizard's import path, which re-verifies the digest.
        package_url=entry.package_url,
        stats=stats,
        published_at=entry.published_at,
        updated_at=entry.updated_at,
        # https-only, and dropped rather than rendered otherwise: this is the
        # one field on the page that sends someone off the instance, and it
        # arrives from a community-writable index.
        vote_url=entry.vote_url if (entry.vote_url or "").startswith("https://") else None,
    )


def _shape_out_from_dict(shape: dict[str, Any] | None) -> ShapeOut | None:
    """The shape as it travels in the index. Malformed geometry costs the
    card its picture, never its entry — the rest of the entry still renders."""
    if not shape:
        return None
    try:
        return ShapeOut.model_validate(shape)
    except ValidationError:
        return None


#: A federated entry whose `requires` the SDK model refuses. The registry
#: published something this instance cannot reason about, so it is surfaced as
#: blocked rather than dropped: a silently missing card is a worse bug report
#: than a card that says why it cannot be installed.
_MALFORMED_REQUIRES = MissingOut(
    kind="plugins", detail="this entry's requirements could not be read"
)


def _federated_entries(
    result: IndexResult, loaded_plugins: dict[str, Any], inputs: _ReadinessInputs
) -> list[CatalogEntry]:
    """The done-when: entries from a verified index appear in the vendor and
    community tiers **with readiness computed locally**.

    Locally is the point — the index is a static file that knows nothing
    about this workspace, and the catalog promises nothing about the workspace is
    ever sent. Both hold only because this loop runs here.
    """
    items: list[CatalogEntry] = []
    for entry in result.entries:
        try:
            requires = TemplateRequires.model_validate(entry.requires.model_dump())
        except ValidationError:
            items.append(
                _registry_catalog_entry(
                    entry,
                    readiness="blocked",
                    missing=[_MALFORMED_REQUIRES],
                    requires=TemplateRequires(),
                )
            )
            continue
        readiness, missing = _compute_readiness(requires, loaded_plugins, inputs)
        items.append(
            _registry_catalog_entry(entry, readiness=readiness, missing=missing, requires=requires)
        )
    return items


async def _load_federated(
    request: Request, conn: AsyncConnection
) -> tuple[IndexResult | None, RegistryConfig]:
    """Read the gate, and fetch only if it is on.

    **No client is constructed when the setting is off** — that is how the
    "the setting off ⇒ no fetch is attempted at all" is provable rather than
    merely true today.
    """
    settings = getattr(request.app.state, "settings", None) or Settings()
    config = await read_registry_config(conn, default_url=settings.registry_url)
    if not config.enabled:
        return None, config
    factory = getattr(request.app.state, "registry_http_client_factory", None) or (
        lambda: SafeHttpClient(max_response_bytes=MAX_INDEX_BYTES)
    )
    client = factory()
    try:
        result = await load_index(
            url=config.url, public_key=settings.registry_public_key, client=client
        )
    finally:
        await client.aclose()
    return result, config


# The `InstallResult` field name and the `template_install_resources.kind`
# it records as. `skill_versions` is deliberately absent — it is a second map
# over the same skills already covered by `skills`.
_RESOURCE_KIND_FIELDS: tuple[tuple[str, str], ...] = (
    ("flows", "Flow"),
    ("agents", "Agent"),
    ("skills", "Skill"),
    ("personas", "Persona"),
    ("knowledge_bases", "KnowledgeBase"),
    ("policies", "Policy"),
    ("knowledge_sources", "KnowledgeSource"),
    ("nodes", "Node"),
    ("eval_suites", "EvalSuite"),
    ("assets", "Asset"),
)


def _install_source(body: PackageSource) -> tuple[str, str | None]:
    """The same discriminator `_acquire` validated, restated as
    `template_installs.source_kind` / `source_ref` — gallery slug, URL,
    workspace slug or registry entry id, `None` for an inline upload.

    `workspace` and `registry` joined the enum in `1789600000`. Until then a
     workspace install recorded itself as a **file** upload, which made the
    installs list say a template came from someone's disk when it came from the
    workspace catalog — provenance that reads wrong is worse than none.
    """
    if body.gallery is not None:
        return "gallery", body.gallery
    if body.url is not None:
        return "url", body.url
    if body.workspace is not None:
        return "workspace", body.workspace
    if body.registry is not None:
        return "registry", body.registry
    return "file", None


async def _record_install(
    conn: AsyncConnection,
    ctx: WorkspaceContext,
    body: ImportRequest,
    package: TemplatePackage,
    result: InstallResult,
) -> tuple[str, int]:
    """One `template_installs` row for the import event, one
    `template_install_resources` row per created resource. Runs inside the
    caller's install transaction, so a mid-install failure leaves no orphan
    provenance rows (the `0035` guarantee)."""
    source_kind, source_ref = _install_source(body)
    source = package.manifest.metadata.source
    install_id = (
        await conn.execute(
            text(
                "INSERT INTO template_installs"
                " (workspace_id, package_name, package_version, source_kind,"
                "  source_ref, acknowledged_grants, imported_by,"
                "  source_instance, source_flow_id, bindings)"
                " VALUES (:ws, :name, :version, CAST(:source_kind AS template_source_kind),"
                "  :source_ref, :acknowledged, :imported_by,"
                "  :source_instance, :source_flow_id, CAST(:bindings AS jsonb))"
                " RETURNING id"
            ),
            {
                "ws": ctx.workspace_id,
                "name": package.manifest.metadata.name,
                "version": package.manifest.metadata.version,
                "source_kind": source_kind,
                "source_ref": source_ref,
                "acknowledged": bool(body.acknowledged_grants),
                "imported_by": _actor_user_id(ctx.principal),
                # What the next promotion of this
                # workflow matches on, and the bindings it pre-fills from.
                "source_instance": source.instance if source else None,
                "source_flow_id": source.flow_id if source else None,
                "bindings": json.dumps(
                    {"credentials": dict(body.credentials), "models": dict(body.models)}
                ),
            },
        )
    ).scalar_one()

    resource_count = 0
    for field_name, kind in _RESOURCE_KIND_FIELDS:
        created: dict[str, str] = getattr(result, field_name)
        for slug, resource_id in created.items():
            await conn.execute(
                text(
                    "INSERT INTO template_install_resources"
                    " (workspace_id, install_id, kind, slug, resource_id, disposition)"
                    " VALUES (:ws, :install_id, :kind, :slug, :resource_id, :disposition)"
                ),
                {
                    "ws": ctx.workspace_id,
                    "install_id": install_id,
                    "kind": kind,
                    "slug": slug,
                    "resource_id": resource_id,
                    # A reused resource is one the workspace owned
                    # before this install, so no lifecycle operation may delete
                    # it. Recorded at write time because it cannot be inferred
                    # later — the row looks identical either way.
                    # workflow-promote: `updated` — a new draft or version
                    # written onto something the workspace already had.
                    "disposition": (
                        "updated"
                        if (kind, slug) in result.updated
                        else "reused"
                        if (kind, slug) in result.reused
                        else "created"
                    ),
                },
            )
            resource_count += 1
    return str(install_id), resource_count


# The table each directly-modeled kind lives in — all six share a `name`
# column, which doubles as the display name (there is no separate title
# field anywhere in this closure).
# Put into SQL as identifiers, so only these names type-check.
DirectKindTable = Literal[
    "flows", "agents", "skills", "personas", "knowledge_bases", "policies", "eval_suites", "assets"
]

_DIRECT_KIND_TABLES: dict[str, DirectKindTable] = {
    "Flow": "flows",
    "Agent": "agents",
    "Skill": "skills",
    "Persona": "personas",
    "KnowledgeBase": "knowledge_bases",
    "Policy": "policies",
    "EvalSuite": "eval_suites",
    "Asset": "assets",
}

# KnowledgeSource and Node are declarative extensions (0051): both kinds
# share one table, keyed apart by `family`, and `name` there is already the
# author-facing identifier — not a separate display column.
_DECLARATIVE_KIND_FAMILIES: dict[str, str] = {
    "KnowledgeSource": GROUP_KNOWLEDGE_SOURCES,
    "Node": GROUP_NODES,
}


def _known_kind(kind: str) -> bool:
    """Whether this server build has a display-name join for `kind` at all —
    the line `exists` is computed against. A resource of a *known* kind
    absent from `_resolve_display_names`'s result is the tombstone case
    (`exists: false`); a resource of an *unknown* kind (a future ninth kind
    added to `_RESOURCE_KIND_FIELDS` without a matching table/family here)
    is neither confirmed gone nor confirmed present, but reporting it as
    deleted would be actively false, so it reads as `exists: true` with no
    resolvable name instead."""
    return kind in _DIRECT_KIND_TABLES or kind in _DECLARATIVE_KIND_FAMILIES


async def _resolve_display_names(
    conn: AsyncConnection, workspace_id: str, rows: Sequence[Any]
) -> dict[tuple[str, str], str]:
    """`display_name` for a batch of `(kind, resource_id)` resource rows.
    One query per *kind actually present* — eight is the ceiling, not the
    common case, since most installs don't touch every kind. A resource_id
    missing from its table is the tombstone case (the deletion semantics):
    it is simply absent from the returned mapping, not an error."""
    by_kind: dict[str, list[str]] = {}
    for row in rows:
        by_kind.setdefault(row.kind, []).append(str(row.resource_id))

    names: dict[tuple[str, str], str] = {}
    for kind, ids in by_kind.items():
        if kind in _DIRECT_KIND_TABLES:
            table = _DIRECT_KIND_TABLES[kind]
            found = await conn.execute(
                text(f"SELECT id, name FROM {table} WHERE workspace_id = :ws AND id = ANY(:ids)"),
                {"ws": workspace_id, "ids": ids},
            )
        elif kind in _DECLARATIVE_KIND_FAMILIES:
            found = await conn.execute(
                text(
                    "SELECT id, name FROM declarative_extensions"
                    " WHERE workspace_id = :ws AND family = :family AND id = ANY(:ids)"
                ),
                {"ws": workspace_id, "family": _DECLARATIVE_KIND_FAMILIES[kind], "ids": ids},
            )
        else:
            continue  # forward compat: an unrecognized kind resolves to no name
        for found_row in found:
            names[(kind, str(found_row.id))] = found_row.name
    return names


# -- routes ---------------------------------------------------------------------


class RegistryConfigOut(BaseModel):
    """The registry settings as read. `default_url` travels so the settings form can show what
    clearing the override would fall back to, without a second request."""

    enabled: bool
    url: str
    url_is_override: bool
    default_url: str


class RegistryConfigIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    #: `None` or "" clears the override and follows the instance default.
    url: str | None = None


def _parse_export_version(version: str) -> str | int:
    if version in ("published", "draft"):
        return version
    if version.isdigit() and int(version) > 0:
        return int(version)
    raise ApiError(
        422, "validation_error", "version must be 'published', 'draft' or a version number"
    )


@templates_router.get("/flows/{flow_id}/export")
async def export_flow(
    flow_id: str,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
    version: str = "published",
    include_evals: bool = False,
) -> Response:
    """The flow + its dependency closure as a downloadable template zip.

    `version` defaults to the **published** version —
    what was tested, gated and is running — and falls back to the draft with a
    warning when the flow was never published. The package is stamped with
    `metadata.source`, so importing it again updates the flow the first
    import created. `include_evals` carries the gate suites.

    Warnings travel in `X-Tamtree-Export-Warnings` (a percent-encoded JSON
    list) and the exported version in `X-Tamtree-Export-Version`, because the
    body is the zip."""
    settings = getattr(request.app.state, "settings", None) or Settings()
    store = (
        WorkspaceObjectStore(deps.object_store, ctx.workspace_id)
        if deps.object_store is not None
        else None
    )
    async with _tx(deps, ctx.workspace_id) as conn:
        try:
            package = await export_flow_package(
                conn,
                deps.registry,
                flow_id,
                version=_parse_export_version(version),
                provenance=True,
                instance=settings.public_url,
                include_evals=include_evals,
                store=store,
            )
        except TemplateError as error:
            raise _api_error(error) from error
        source = package.manifest.metadata.source
        await record_audit(
            conn,
            ctx,
            action="template.export",
            target_type="flow",
            target_id=flow_id,
            metadata={
                "version": source.version if source else None,
                "include_evals": include_evals,
            },
        )
    data = package_to_zip(package)
    filename = f"{package.manifest.metadata.name}-template.zip"
    source = package.manifest.metadata.source
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Tamtree-Export-Version": str(source.version)
            if source and source.version
            else "draft",
            "X-Tamtree-Export-Warnings": quote(json.dumps(package.warnings)),
        },
    )


async def _previous_bindings(
    conn: AsyncConnection, workspace_id: str, package: TemplatePackage
) -> BindingsOut:
    """The bindings the latest earlier install of this workflow — by
    provenance, else by package name — chose here, keeping only targets that
    still exist with the type the slot needs. A stale id pre-filled into the
    wizard would fail the install with `mapping_invalid`; an empty select the
    user fills in is the better failure."""
    source = package.manifest.metadata.source
    row = (
        await conn.execute(
            text(
                "SELECT bindings FROM template_installs WHERE workspace_id = :ws"
                " AND (source_flow_id = :flow_id OR (CAST(:flow_id AS text) IS NULL"
                "      AND package_name = :name))"
                " ORDER BY created_at DESC LIMIT 1"
            ),
            {
                "ws": workspace_id,
                "flow_id": source.flow_id if source else None,
                "name": package.manifest.metadata.name,
            },
        )
    ).first()
    if row is None or not isinstance(row.bindings, dict):
        return BindingsOut()
    requires = package.manifest.spec.requires
    out = BindingsOut()
    saved_credentials = row.bindings.get("credentials") or {}
    for slot in requires.credentials:
        credential_id = saved_credentials.get(slot.slot)
        if not credential_id:
            continue
        found = (
            await conn.execute(
                text("SELECT 1 FROM credentials WHERE id = CAST(:id AS uuid) AND type = :type"),
                {"id": str(credential_id), "type": slot.type},
            )
        ).first()
        if found is not None:
            out.credentials[slot.slot] = str(credential_id)
    saved_models = row.bindings.get("models") or {}
    for model_slot in requires.models:
        profile_id = saved_models.get(model_slot.slot)
        if not profile_id:
            continue
        found = (
            await conn.execute(
                text("SELECT 1 FROM model_profiles WHERE id = CAST(:id AS uuid)"),
                {"id": str(profile_id)},
            )
        ).first()
        if found is not None:
            out.models[model_slot.slot] = str(profile_id)
    return out


async def _app_requirements(
    conn: AsyncConnection, package: TemplatePackage
) -> list[AppRequirementOut]:
    """Each App the package's App steps run, and whether this workspace
    has it at every pinned version — the inspect-time half of install's
    `app_missing` refusal, so the wizard can say so before anyone clicks."""
    out: list[AppRequirementOut] = []
    for app in package.manifest.spec.requires.apps:
        row = (
            await conn.execute(
                text(
                    "SELECT a.id, COALESCE(array_agg(v.version)"
                    "   FILTER (WHERE v.version IS NOT NULL), '{}') AS versions"
                    " FROM apps a LEFT JOIN app_versions v ON v.app_id = a.id"
                    " WHERE a.slug = :slug GROUP BY a.id"
                ),
                {"slug": app.slug},
            )
        ).first()
        present = row is not None and set(app.versions) <= {int(v) for v in row.versions}
        out.append(AppRequirementOut(slug=app.slug, versions=app.versions, present=present))
    return out


def _source_out(package: TemplatePackage) -> SourceOut | None:
    source = package.manifest.metadata.source
    if source is None:
        return None
    return SourceOut(
        instance=source.instance,
        flow_id=source.flow_id,
        version=source.version,
        content_sha=source.content_sha,
    )


def _post_import_checklist(
    package: TemplatePackage, result: InstallResult, deps: V1Deps
) -> list[ChecklistItemOut]:
    """What is still left to do before the imported workflow
    works here, worked out from what the install actually did. Ordered the way
    the user does it: connections, then content, then publish, then turn on."""
    manifests = {name: impl.manifest for name, impl in deps.registry.nodes().items()}
    requires = package.manifest.spec.requires
    items: list[ChecklistItemOut] = []
    root_slug = package.manifest.metadata.name
    root_flow = result.flows.get(root_slug) or next(iter(result.flows.values()), None)

    slot_count = len(requires.credentials) + len(requires.models)
    if slot_count:
        items.append(
            ChecklistItemOut(
                kind="slots",
                title="Credentials and models connected",
                detail=f"{slot_count} connection(s) mapped to this workspace's own.",
                done=True,
            )
        )
    if result.assets:
        items.append(
            ChecklistItemOut(
                kind="assets",
                title="Files added to the Asset Library",
                detail=", ".join(sorted(result.assets)),
                done=True,
            )
        )
    if result.package_sets:
        items.append(
            ChecklistItemOut(
                kind="packages",
                title="Code step packages are installing",
                detail="They resolve in the background; a test run waits for them.",
                done=True,
            )
        )
    if requires.tools:
        items.append(
            ChecklistItemOut(
                kind="tools",
                title="Reconnect tools",
                detail=(
                    "The original agents used "
                    + ", ".join(t.name for t in requires.tools)
                    + ". Tools never travel — attach this workspace's equivalents."
                ),
            )
        )
    new_kbs = [
        slug
        for slug in result.knowledge_bases
        if ("KnowledgeBase", slug) not in result.reused
        and ("KnowledgeBase", slug) not in result.updated
    ]
    if new_kbs:
        items.append(
            ChecklistItemOut(
                kind="knowledge",
                title="Add documents to the new knowledge bases",
                detail=(
                    ", ".join(new_kbs)
                    + " arrived empty — documents and data-table rows never travel."
                ),
            )
        )

    trigger_flows: list[tuple[str, bool]] = []  # (slug, has a webhook trigger)
    for flow in package.by_kind("Flow"):
        nodes = flow.spec.get("nodes") or []
        types = [str(node.get("type", "")) for node in nodes if isinstance(node, dict)]
        triggers = [t for t in types if getattr(manifests.get(t), "kind", None) == "trigger"]
        if triggers:
            trigger_flows.append((flow.metadata.name, any("webhook" in t for t in triggers)))
    for slug, has_webhook in trigger_flows:
        updated = ("Flow", slug) in result.updated
        if has_webhook and not updated:
            items.append(
                ChecklistItemOut(
                    kind="webhook",
                    title=f"Point callers at the new webhook URL for “{slug}”",
                    detail="A new workflow gets a new URL. Copy it from the trigger step.",
                    flow_id=result.flows.get(slug),
                )
            )

    gated = {
        str(gate.get("flow"))
        for suite in package.by_kind("EvalSuite")
        for gate in suite.spec.get("gates") or []
    }
    if root_flow is not None:
        is_update = ("Flow", root_slug) in result.updated
        items.append(
            ChecklistItemOut(
                kind="publish",
                title="Publish the new draft" if is_update else "Publish the workflow",
                detail=(
                    "Publishing runs the evaluation gate first and activates the version"
                    " only if it passes."
                    if root_slug in gated
                    else "No evaluation gate came with it, so publishing activates the"
                    " version straight away."
                ),
                flow_id=root_flow,
            )
        )
    for slug, _ in trigger_flows:
        updated = ("Flow", slug) in result.updated
        items.append(
            ChecklistItemOut(
                kind="triggers",
                title=(
                    f"Triggers on “{slug}” keep running the published version"
                    if updated
                    else f"Turn on “{slug}” after publishing"
                ),
                detail=(
                    "They pick up the new version when you publish."
                    if updated
                    else "Imported workflows arrive off, so nothing fires until you say so."
                ),
                done=updated,
                flow_id=result.flows.get(slug),
            )
        )
    return items


def _inspect_response(
    package: TemplatePackage, deps: V1Deps, collisions: list[Collision] | None = None
) -> InspectResponse:
    check_plugin_requirements(package, deps.registry)
    scan_package_for_secrets(package)
    lint_external_slot_refs(package)

    # Security pass: anything executing author-supplied code gets
    # flagged for explicit review — detected by a manifest param of type
    # "code" so plugin-provided code nodes are covered too
    manifests = {name: impl.manifest for name, impl in deps.registry.nodes().items()}
    code_types = {
        name
        for name, manifest in manifests.items()
        if any(param.type == "code" for param in manifest.params)
    }
    code_nodes: list[str] = []
    for _, resource in package.resources:
        if resource.kind != "Flow":
            continue
        for node in resource.spec.get("nodes", []):
            if str(node.get("type", "")) in code_types:
                code_nodes.append(f"{resource.metadata.name}/{node.get('id', '?')}")

    requires = package.manifest.spec.requires
    meta = package.manifest.metadata
    return InspectResponse(
        name=meta.name,
        version=meta.version,
        description=meta.description,
        resources=_resource_summaries(package),
        credentials=[CredentialSlotOut(slot=c.slot, type=c.type) for c in requires.credentials],
        models=[ModelSlotOut(slot=m.slot, capability=m.capability) for m in requires.models],
        plugins=[
            PluginRequirementOut(name=p.name, contracts=dict(p.contracts)) for p in requires.plugins
        ],
        grants=_grants_out(derive_package_grants(package)),
        collisions=[_collision_out(c) for c in collisions or []],
        security=SecuritySummary(
            skills_scanned_async=[r.metadata.name for r in package.by_kind("Skill")],
            code_nodes=code_nodes,
            tools_expected=[t.name for t in requires.tools],
            policies_installed_as_advisory=[r.metadata.name for r in package.by_kind("Policy")],
        ),
    )


def _collision_out(collision: Collision) -> CollisionOut:
    return CollisionOut(
        kind=collision.key.split(":", 1)[0],
        package_name=collision.package_name,
        existing_id=collision.existing_id,
        existing_name=collision.existing_name,
        match=collision.match,
        reuse=collision.reuse,
        reuse_blocked_reason=collision.reuse_blocked_reason,
        delta=(
            AgentDeltaOut(
                missing_skills=collision.delta.missing_skills,
                missing_policies=collision.delta.missing_policies,
                persona_conflict=collision.delta.persona_conflict,
                verdict=collision.delta.verdict,
            )
            if collision.delta is not None
            else None
        ),
        suggested_name=collision.suggested_name,
        update=collision.update,
    )


def _grants_out(grants: PackageGrants) -> GrantsOut:
    return GrantsOut(
        endpoints=[
            GrantEndpointOut(
                host=endpoint.host,
                resources=endpoint.resources,
                user_supplied=endpoint.user_supplied,
            )
            for endpoint in grants.endpoints
        ],
        credentials=[
            GrantCredentialOut(type=credential.type, resources=credential.resources)
            for credential in grants.credentials
        ],
        adds=[
            GrantAdditionOut(kind=addition.kind, name=addition.name, version=addition.version)
            for addition in grants.adds
        ],
        settings=list(grants.settings),
    )


@templates_router.post("/templates/inspect")
async def inspect_template(
    body: InspectRequest, request: Request, ctx: WorkspaceDep, deps: DepsDep
) -> InspectResponse:
    package = await _acquire(body, ctx, deps, request)
    try:
        # Read-only, in the caller's workspace scope: what the wizard's Names
        # step is built from, and what it skips itself when empty.
        async with _tx(deps, ctx.workspace_id) as conn:
            collisions = await detect_collisions(conn, ctx.workspace_id, package, mode=body.mode)
            bindings = await _previous_bindings(conn, ctx.workspace_id, package)
            apps = await _app_requirements(conn, package)
        response = _inspect_response(package, deps, collisions)
        response.source = _source_out(package)
        response.previous_bindings = bindings
        response.apps = apps
        return response
    except TemplateError as error:
        raise _api_error(error) from error


@templates_router.post("/templates/import", status_code=201)
async def import_template(
    body: ImportRequest, request: Request, ctx: WorkspaceDep, deps: DepsDep
) -> ImportResponse:
    package = await _acquire(body, ctx, deps, request)
    grants = derive_package_grants(package)
    if not grants.is_empty() and not body.acknowledged_grants:
        # The consent gate. A 422 rather than a silent install: the summary
        # comes back with the refusal, so a client that has not shown it can,
        # and a headless caller (git sync, CI) sees exactly what it is agreeing
        # to when it sets the flag.
        raise ApiError(
            422,
            "grants_not_acknowledged",
            "this package can reach external endpoints or use credentials — "
            "review what it will be able to do, then import with "
            "`acknowledged_grants: true`",
            detail=_grants_out(grants).model_dump(mode="json"),
        )
    async with _tx(deps, ctx.workspace_id) as conn:
        try:
            # Re-detected, not trusted from `inspect`: the workspace can change
            # between the two requests. Unanswered collisions rename.
            plan = await resolve_dispositions(
                conn,
                ctx.workspace_id,
                package,
                {key: value.model_dump() for key, value in body.dispositions.items()},
                mode=body.mode,
            )
            result = await install_template_package(
                conn,
                ctx.workspace_id,
                deps.registry,
                package,
                credential_map=dict(body.credentials),
                model_map=dict(body.models),
                plan=plan,
                store=(
                    WorkspaceObjectStore(deps.object_store, ctx.workspace_id)
                    if deps.object_store is not None
                    else None
                ),
            )
        except TemplateError as error:
            raise _api_error(error) from error
        install_id, resource_count = await _record_install(conn, ctx, body, package, result)
        await record_flow_bases(conn, install_id, body.gallery, package)  # managed templates
        await record_audit(
            conn,
            ctx,
            action="template.import",
            target_type="template",
            target_id=install_id,
            metadata={
                "template": package.manifest.metadata.name,
                "version": package.manifest.metadata.version,
                "flows": len(result.flows),
                "resource_count": resource_count,
                "mode": body.mode,
                "updated": sorted(f"{kind}:{slug}" for kind, slug in result.updated),
                # Record *what* was consented to: "they agreed" is unanswerable
                # six months later; the summary is not.
                "grants": _grants_out(grants).model_dump(mode="json"),
                "acknowledged_grants": bool(body.acknowledged_grants),
            },
        )
    # imported skills go through the quarantine machinery: the async
    # injection re-scan dispatches after the install commits
    for version_id in result.skill_versions.values():
        await _dispatch_skill_scan(deps, ctx.workspace_id, version_id)
    # The package sets the install created, resolved the way a studio
    # save resolves them — after the commit, so the workflow finds the row.
    if result.package_sets:
        from tamtree_server.code.packages import dispatch_resolution

        await dispatch_resolution(deps, ctx.workspace_id, result.package_sets)
    return ImportResponse(
        install_id=install_id,
        flows=result.flows,
        agents=result.agents,
        skills=result.skills,
        personas=result.personas,
        knowledge_bases=result.knowledge_bases,
        policies=result.policies,
        updated=sorted(f"{kind}:{slug}" for kind, slug in result.updated),
        eval_suites=result.eval_suites,
        test_cases=result.test_cases,
        assets=result.assets,
        checklist=_post_import_checklist(package, result, deps),
    )


@templates_router.get("/templates/gallery")
async def list_gallery(ctx: WorkspaceDep, deps: DepsDep) -> GalleryPage:
    """The packaged examples shipped with this instance (first-run
    gallery); each entry imports via `{"gallery": name}` (the directory name)."""
    items: list[GalleryEntry] = []
    unloadable: list[str] = []
    root = gallery_dir()
    if root.is_dir():
        for manifest_path in sorted(root.glob(f"*/{MANIFEST_PATH}")):
            try:
                manifest = TemplateManifest.model_validate(
                    yaml.safe_load(manifest_path.read_text())
                )
            except (ValueError, yaml.YAMLError) as error:
                # The `continue` is right — one broken example must not take
                # the whole page down — but it used to be the *only* thing that
                # happened, so a template with one bad enum value was
                # indistinguishable from a template that was never installed.
                # An operator can list the failures with
                # `tamtree template validate --gallery`.
                logger.warning(
                    "gallery template %r failed to load, skipping: %s",
                    manifest_path.parent.name,
                    error,
                )
                unloadable.append(manifest_path.parent.name)
                continue
            items.append(
                GalleryEntry(
                    name=manifest_path.parent.name,
                    version=manifest.metadata.version,
                    description=manifest.metadata.description,
                )
            )
    if unloadable:
        logger.warning(
            "%d of %d gallery template(s) could not be loaded: %s",
            len(unloadable),
            len(items) + len(unloadable),
            ", ".join(unloadable),
        )
    return GalleryPage(items=items)


def _gallery_packages() -> list[tuple[str, TemplatePackage]]:
    """Every bundled example that parses cleanly — `(gallery slug, package)`.
    A broken example is skipped, never breaks the catalog — the same property
    `list_gallery` already has for the plain gallery."""
    root = gallery_dir()
    packages: list[tuple[str, TemplatePackage]] = []
    skipped: list[str] = []
    if not root.is_dir():
        return packages
    for manifest_path in sorted(root.glob(f"*/{MANIFEST_PATH}")):
        slug = manifest_path.parent.name
        try:
            package = parse_package_zip(_load_gallery_package(slug))
        except (TemplateError, ApiError) as error:
            # Same swallow, same reason, and until now the same silence.
            logger.warning("gallery template %r failed to parse, skipping: %s", slug, error)
            skipped.append(slug)
            continue
        packages.append((slug, package))
    if skipped:
        logger.warning(
            "%d of %d gallery template(s) could not be parsed: %s",
            len(skipped),
            len(packages) + len(skipped),
            ", ".join(skipped),
        )
    return packages


@templates_router.get("/templates/catalog")
async def list_catalog(request: Request, ctx: WorkspaceDep, deps: DepsDep) -> CatalogPage:
    """The enriched gallery (entries) with readiness computed
    against this workspace. Additive — `GET /templates/gallery` above is
    untouched; the frontend moves to this route.

    The vendor and community tiers come from the signed registry index, when
    the workspace has turned them on. All four tiers are the same entry shape
    and all four have readiness computed here, against this workspace —
    federation changes where an entry's *description* came from, never where
    the judgement about it is made."""
    manifests = {name: impl.manifest for name, impl in deps.registry.nodes().items()}
    loaded_plugins = deps.registry.plugins()
    async with _tx(deps, ctx.workspace_id) as conn:
        inputs = await _readiness_inputs(conn, ctx.workspace_id)
        rows = await list_workspace_templates(conn)
        federated, config = await _load_federated(request, conn)
    items: list[CatalogEntry] = []
    for _slug, package in _gallery_packages():
        requires = package.manifest.spec.requires
        readiness, missing = _compute_readiness(requires, loaded_plugins, inputs)
        shape = _primary_flow_shape(package, manifests)
        items.append(
            _catalog_entry(
                package, source="official", readiness=readiness, missing=missing, shape=shape
            )
        )
    # The second tier. Readiness is computed the same way and against the same
    # workspace — a published template can be as unready as a bundled one.
    for row in rows:
        manifest = TemplateManifest.model_validate(row.manifest)
        readiness, missing = _compute_readiness(manifest.spec.requires, loaded_plugins, inputs)
        items.append(_workspace_catalog_entry(row, readiness=readiness, missing=missing))
    # The third and fourth tiers. An `unverified` or `unreachable` index
    # contributes **zero** entries — the registry rules forbid falling back to unverified
    # content, and the official and workspace tiers have to keep
    # working regardless. Neither state is allowed to empty the page.
    if federated is not None:
        items.extend(_federated_entries(federated, loaded_plugins, inputs))
    return CatalogPage(
        items=items,
        federation=CatalogFederationOut(
            enabled=config.enabled,
            state=federated.state if federated is not None else "disabled",
            age_seconds=federated.age_seconds if federated is not None else None,
            generated_at=federated.generated_at if federated is not None else None,
        ),
    )


# -- The community-catalog gate ----------------------------------
#
# Declared ahead of `/templates/{source}/{name}` for the same path-precedence
# reason `/judge-profile` is: a one-segment literal cannot be swallowed by a
# two-segment parameterised route today, but the ordering is free insurance if
# either route ever grows a segment.


@templates_router.get("/templates/registry")
async def get_registry_config(
    request: Request, ctx: WorkspaceDep, deps: DepsDep
) -> RegistryConfigOut:
    """The workspace's community-catalog configuration.

    Readable by any member (`viewer`) — the catalog page renders a different
    empty state depending on whether the tiers are off or merely empty, so it
    has to be able to ask. Changing it is `admin`; see the PUT.
    """
    settings = getattr(request.app.state, "settings", None) or Settings()
    async with _tx(deps, ctx.workspace_id) as conn:
        config = await read_registry_config(conn, default_url=settings.registry_url)
    return RegistryConfigOut(
        enabled=config.enabled,
        url=config.url,
        url_is_override=config.url_is_override,
        default_url=settings.registry_url,
    )


@templates_router.put("/templates/registry")
async def put_registry_config(
    body: RegistryConfigIn, request: Request, ctx: WorkspaceDep, deps: DepsDep
) -> RegistryConfigOut:
    """Turn the community catalog on or off, and optionally point this workspace
    at its own mirror. The route rule (`manage:templates`) gates it; audited
    either way."""
    override = (body.url or "").strip() or None
    if override is not None and not override.startswith("https://"):
        # Refused here as well as at fetch time. `SafeHttpClient` is what
        # actually stops SSRF and fetches through it, but a plain
        # sentence at the moment of typing beats a failed fetch an hour later.
        raise ApiError(422, "invalid_url", "the registry URL must start with https://")

    settings = getattr(request.app.state, "settings", None) or Settings()
    async with _tx(deps, ctx.workspace_id) as conn:
        before = await read_registry_config(conn, default_url=settings.registry_url)
        await write_registry_config(conn, enabled=body.enabled, url_override=override)
        await record_audit(
            conn,
            ctx,
            action="workspace.community_catalog",
            target_type="workspace",
            target_id=ctx.workspace_id,
            metadata={
                "enabled": body.enabled,
                "was_enabled": before.enabled,
                # The URL is operator configuration, not workspace content —
                # recording it is what makes "who pointed us at that mirror"
                # answerable.
                "url_override": override,
                "was_url_override": before.url if before.url_is_override else None,
            },
        )
    return RegistryConfigOut(
        enabled=body.enabled,
        url=override or settings.registry_url,
        url_is_override=override is not None,
        default_url=settings.registry_url,
    )


@templates_router.get("/templates/installs")
async def list_installs(ctx: WorkspaceDep, deps: DepsDep) -> InstallListOut:
    """ "what did package X give me" — every install in this workspace,
    newest first."""
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT ti.id, ti.package_name, ti.package_version, ti.source_kind,"
                    "  ti.source_ref, u.display_name AS imported_by_name, ti.created_at,"
                    "  (SELECT count(*) FROM template_install_resources r"
                    "    WHERE r.install_id = ti.id) AS resource_count"
                    " FROM template_installs ti LEFT JOIN users u ON u.id = ti.imported_by"
                    " ORDER BY ti.created_at DESC"
                )
            )
        ).all()
    return InstallListOut(
        items=[
            InstallSummaryOut(
                id=str(row.id),
                package_name=row.package_name,
                package_version=row.package_version,
                source_kind=row.source_kind,
                source_ref=row.source_ref,
                imported_by_name=row.imported_by_name,
                created_at=row.created_at,
                resource_count=row.resource_count,
            )
            for row in rows
        ]
    )


@templates_router.get("/templates/installs/{install_id}")
async def get_install(install_id: str, ctx: WorkspaceDep, deps: DepsDep) -> InstallDetailOut:
    """ "what did package X give me", one install's full resource list.
    A tombstoned resource (the deletion semantics) renders with
    `exists: false` and `display_name: null` rather than dropping out — a
    package the workspace has since edited down still answers the question."""
    async with _tx(deps, ctx.workspace_id) as conn:
        install_row = (
            await conn.execute(
                text(
                    "SELECT ti.id, ti.package_name, ti.package_version, ti.source_kind,"
                    "  ti.source_ref, u.display_name AS imported_by_name, ti.created_at"
                    " FROM template_installs ti LEFT JOIN users u ON u.id = ti.imported_by"
                    " WHERE ti.id = :id"
                ),
                {"id": install_id},
            )
        ).one_or_none()
        if install_row is None:
            raise ApiError(404, "not_found", "no install with that id in this workspace")
        resource_rows = (
            await conn.execute(
                text(
                    "SELECT kind, slug, resource_id FROM template_install_resources"
                    " WHERE install_id = :id ORDER BY kind, slug"
                ),
                {"id": install_id},
            )
        ).all()
        display_names = await _resolve_display_names(conn, ctx.workspace_id, resource_rows)

    return InstallDetailOut(
        id=str(install_row.id),
        package_name=install_row.package_name,
        package_version=install_row.package_version,
        source_kind=install_row.source_kind,
        source_ref=install_row.source_ref,
        imported_by_name=install_row.imported_by_name,
        created_at=install_row.created_at,
        resource_count=len(resource_rows),
        resources=[
            InstallResourceOut(
                kind=row.kind,
                slug=row.slug,
                resource_id=str(row.resource_id),
                display_name=display_names.get((row.kind, str(row.resource_id))),
                exists=(not _known_kind(row.kind))
                or (row.kind, str(row.resource_id)) in display_names,
            )
            for row in resource_rows
        ],
    )


@templates_router.get("/templates/origin/{kind}/{resource_id}")
async def get_origin(kind: str, resource_id: str, ctx: WorkspaceDep, deps: DepsDep) -> OriginOut:
    """ "where did this resource come from" — a standalone lookup a detail
    page fetches alongside its main query, rather than a field threaded
    through every detail response (seven detail APIs would each need a new
    join for a chip off their critical path)."""
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT ti.id AS install_id, ti.package_name, ti.package_version,"
                    "  tir.slug, tir.created_at AS imported_at"
                    " FROM template_install_resources tir"
                    " JOIN template_installs ti ON ti.id = tir.install_id"
                    " WHERE tir.workspace_id = :ws AND tir.kind = :kind"
                    "  AND tir.resource_id = :resource_id"
                ),
                {"ws": ctx.workspace_id, "kind": kind, "resource_id": resource_id},
            )
        ).one_or_none()
    if row is None:
        raise ApiError(404, "not_found", "no recorded origin for this resource")
    return OriginOut(
        install_id=str(row.install_id),
        package_name=row.package_name,
        package_version=row.package_version,
        slug=row.slug,
        imported_at=row.imported_at,
    )


# Registered last: `{source}/{name}` is a two-segment catch-all, and Starlette
# matches routes in registration order — every literal `/templates/<word>` and
# `/templates/installs/{install_id}` route above must be tried first, or this
# would shadow them (e.g. `installs/xyz` parsed as `source="installs"`).
@templates_router.get("/templates/{source}/{name}")
async def get_template_detail(
    source: str, name: str, ctx: WorkspaceDep, deps: DepsDep
) -> TemplateDetailOut:
    """One catalog entry plus the full `inspect` result and the package
    README (raw markdown text — the frontend sanitises and renders).
    Wave A only serves `source == "official"`; Wave C's registry entries and
    Wave B's workspace entries extend this discriminator without moving it."""
    if source != "official":
        raise ApiError(404, "not_found", f"template {source}/{name} not found")
    if not (gallery_dir() / name / MANIFEST_PATH).is_file():
        raise ApiError(404, "not_found", f"template {source}/{name} not found")
    try:
        package = parse_package_zip(_load_gallery_package(name))
    except TemplateError as error:
        raise _api_error(error) from error

    manifests = {n: impl.manifest for n, impl in deps.registry.nodes().items()}
    loaded_plugins = deps.registry.plugins()
    async with _tx(deps, ctx.workspace_id) as conn:
        inputs = await _readiness_inputs(conn, ctx.workspace_id)
    requires = package.manifest.spec.requires
    readiness, missing = _compute_readiness(requires, loaded_plugins, inputs)
    shape = _primary_flow_shape(package, manifests)
    entry = _catalog_entry(
        package, source=source, readiness=readiness, missing=missing, shape=shape
    )

    readme_path = gallery_dir() / name / "README.md"
    readme = readme_path.read_text() if readme_path.is_file() else ""

    return TemplateDetailOut(
        **entry.model_dump(),
        resources=_resource_summaries(package),
        readme=readme,
    )


# -- The workspace catalog tier ---------------------------------------------


class PublishRequest(BaseModel):
    """Publish a flow and its dependency closure into this
    workspace's catalog tier. `catalog` is the modal's edited metadata;
    omitted entirely, the server derives the whole block."""

    flow_id: str
    catalog: dict[str, Any] | None = None


class WorkspaceTemplateOut(BaseModel):
    id: str
    name: str
    slug: str
    version: str
    published_by: str | None
    published_at: datetime
    updated_at: datetime


def _publish_store(deps: V1Deps, workspace_id: str) -> WorkspaceObjectStore:
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store unavailable")
    return WorkspaceObjectStore(deps.object_store, workspace_id)


def _out(row: WorkspaceTemplateRow) -> WorkspaceTemplateOut:
    return WorkspaceTemplateOut(
        id=row.id,
        name=row.name,
        slug=row.slug,
        version=row.version,
        published_by=row.published_by,
        published_at=row.published_at,
        updated_at=row.updated_at,
    )


# -- What publishing is about to do -----------------------------------------


class StrippedOut(BaseModel):
    """One line of the modal's "what will be stripped" list. `kind`
    groups the lines under a heading; `detail` is the sentence shown."""

    kind: str  # "credentials" | "knowledge" | "triggers"
    detail: str


class CatalogPrefillOut(BaseModel):
    """The derived catalog metadata, handed over as the modal's starting form values. Every
    field is editable there, and what comes back is `PublishRequest.catalog`."""

    title: str
    category: str
    summary: str
    integrations: list[str]
    primitives: list[str]
    tags: list[str]
    setup_minutes: int


class PublishedEntryOut(BaseModel):
    """The row a republish would overwrite, when this name is already
    published. `None` for a first publish."""

    id: str
    name: str
    version: str
    published_by: str | None
    published_at: datetime


class PublishPreviewOut(BaseModel):
    """Everything the publish modal needs, in one read-only call.

    It exists because none of the three things the modal shows can be reached
    from a flow id with the other endpoints: `POST /templates/inspect`
    parses a package the caller already holds (`data_base64`/`url`/`gallery`),
    and neither the derived catalog nor the cover's shape is computable in the
    browser — both are server code. Round-tripping the zip out through
    `GET /flows/{id}/export` and back in as base64 would still answer only the
    first of the three.
    """

    flow_id: str
    # The *package* name — `export_flow_package` slugifies the flow's name into
    # it — and the catalog id it derives to. Shown because they are what a
    # slug collision refuses on, and neither is editable in the modal.
    name: str
    slug: str
    version: str
    resources: list[ResourceSummary]
    stripped: list[StrippedOut]
    catalog: CatalogPrefillOut
    shape: ShapeOut | None
    published: PublishedEntryOut | None


def _strip_list(package: TemplatePackage, manifests: dict[str, Any]) -> list[StrippedOut]:
    """The export rules, read back off the package as sentences.

    Nothing here *does* any stripping — `export_flow_package` already did, and
    the package handed in is the stripped one. This reads it back and names
    what is no longer in it, which is what keeps the list from drifting away
    from the behaviour: a credential that still travelled would have failed
    `scan_package_for_secrets` long before reaching this function, and a
    credential slot exists in `requires` precisely because a value was lifted
    out of a node.
    """
    items: list[StrippedOut] = []
    for slot in package.manifest.spec.requires.credentials:
        items.append(
            StrippedOut(
                kind="credentials",
                detail=(
                    f"The {slot.type} credential travels as an empty slot named "
                    f"{slot.slot!r} — whoever installs this picks their own."
                ),
            )
        )
    for resource in package.by_kind("KnowledgeBase"):
        name = resource.metadata.display_name or resource.metadata.name
        items.append(
            StrippedOut(
                kind="knowledge",
                detail=(
                    f"Knowledge base {name!r} travels as its settings only — the "
                    "documents in it stay in this workspace."
                ),
            )
        )
    for resource in package.by_kind("Flow"):
        flow_name = resource.metadata.display_name or resource.metadata.name
        for node in resource.spec.get("nodes", []):
            manifest = manifests.get(str(node.get("type", "")))
            if manifest is not None and manifest.kind == "trigger":
                items.append(
                    StrippedOut(
                        kind="triggers",
                        detail=(
                            f"The {manifest.display_name} trigger in {flow_name!r} arrives "
                            "switched off — an installed flow is a draft until someone "
                            "publishes it."
                        ),
                    )
                )
    return items


@templates_router.get("/flows/{flow_id}/publish-preview")
async def publish_preview(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> PublishPreviewOut:
    """Run the export closure and the secret scan, and report what
    publishing this flow would carry, strip, and be filed under.

    Read-only and unaudited on purpose: it writes nothing and hands back no
    package bytes, so it is a question about a flow rather than an export of
    it. `GET /flows/{id}/export`, which does hand over the bytes, keeps its
    `template.export` audit row.

    The scan runs *here* as well as at publish so a package carrying a
    credential value is refused before the form is filled in rather than after
    — the same refusal, ten fields earlier.
    """
    manifests = {name: impl.manifest for name, impl in deps.registry.nodes().items()}
    async with _tx(deps, ctx.workspace_id) as conn:
        try:
            package = await export_flow_package(conn, deps.registry, flow_id)
            scan_package_for_secrets(package)
        except TemplateError as error:
            raise _api_error(error) from error

        meta = package.manifest.metadata
        derived = derive_catalog(package.manifest, package.resources)
        authored = meta.catalog
        catalog = merged_catalog(
            authored.model_dump(exclude_none=True) if authored is not None else None, derived
        )
        published = await find_workspace_template_by_name(conn, meta.name)

    return PublishPreviewOut(
        flow_id=flow_id,
        name=meta.name,
        slug=template_slug(meta.name),
        version=meta.version,
        resources=_resource_summaries(package),
        stripped=_strip_list(package, manifests),
        catalog=CatalogPrefillOut(
            title=str(catalog["title"]),
            category=str(catalog["category"]),
            summary=str(catalog.get("summary") or ""),
            integrations=[str(value) for value in catalog.get("integrations", [])],
            primitives=[str(value) for value in catalog.get("primitives", [])],
            tags=[str(value) for value in catalog.get("tags", [])],
            setup_minutes=int(catalog["setup_minutes"]),
        ),
        shape=_shape_out(_primary_flow_shape(package, manifests)),
        published=(
            PublishedEntryOut(
                id=published.id,
                name=published.name,
                version=published.version,
                published_by=published.published_by,
                published_at=published.published_at,
            )
            if published is not None
            else None
        ),
    )


def _validated_catalog_edits(edits: dict[str, Any] | None) -> dict[str, Any]:
    """The modal's edits, through `TemplateCatalog` rather than merged raw.

    This block used to be an unchecked `dict`, which was fine while nothing
    sent one: a 70-character title or a ninth tag would have been stored and
    then rendered by a card built for neither. Validating here rather than by
    typing `PublishRequest.catalog` as the model is deliberate — FastAPI's own
    422 is the flat `"invalid request"` envelope plus a pydantic error array,
    while `TemplateCatalog`'s validators already write the sentence a person
    needs ("catalog.title is 74 chars, must be <= 60"). The UI renders the
    server's message; it does not re-derive copy from error codes.

    `exclude_unset` keeps this an edit, not a replacement — a field the modal
    left alone must not overwrite the derivation with this model's default.
    """
    if not edits:
        return {}
    try:
        block = TemplateCatalog.model_validate(edits)
    except ValidationError as error:
        first = error.errors()[0]
        message = str(first.get("msg", "invalid catalog metadata"))
        # pydantic prefixes a `ValueError` raised in a validator; the sentence
        # after it is the one the validator wrote to be read.
        message = message.removeprefix("Value error, ")
        location = ".".join(str(part) for part in first.get("loc", ()))
        raise ApiError(
            422,
            "validation_error",
            message if location in message else f"catalog.{location}: {message}",
            detail={"field": location},
        ) from error
    return block.model_dump(exclude_unset=True, exclude_none=True)


@templates_router.post("/templates/publish")
async def publish_template(
    body: PublishRequest, ctx: WorkspaceDep, deps: DepsDep, response: Response, authz: AuthzDep
) -> WorkspaceTemplateOut:
    """Export → secret-scan → store → row. The five-case contract lives in
    `workspace_templates.publish_workspace_template`; this handler is the
    transaction, the scan and the audit around it."""
    store = _publish_store(deps, ctx.workspace_id)
    manifests = {name: impl.manifest for name, impl in deps.registry.nodes().items()}
    # Before the transaction: a malformed catalog block is the caller's
    # mistake, not a reason to open one and export a package.
    edits = _validated_catalog_edits(body.catalog)

    async with _tx(deps, ctx.workspace_id) as conn:
        try:
            package = await export_flow_package(conn, deps.registry, body.flow_id)
            # The gate that makes publishing safe: a package carrying a
            # credential value never reaches the store, let alone another
            # workspace. Same scanner the import path runs.
            scan_package_for_secrets(package)

            derived = derive_catalog(package.manifest, package.resources)
            authored = package.manifest.metadata.catalog
            catalog = merged_catalog(
                authored.model_dump(exclude_none=True) if authored is not None else None, derived
            )
            # The modal's edits win over both — it is the last human in the loop.
            catalog.update(edits)

            shape = _primary_flow_shape(package, manifests)
            result = await publish_workspace_template(
                conn,
                store,
                workspace_id=ctx.workspace_id,
                name=package.manifest.metadata.name,
                version=package.manifest.metadata.version,
                manifest=package.manifest.model_dump(by_alias=True, exclude_none=True),
                catalog=catalog,
                shape=_shape_payload(shape),
                package=package_to_zip(package),
                actor_user_id=_actor_user_id(ctx.principal),
                actor_is_admin=authz.can("manage:templates"),
            )
        except TemplateError as error:
            raise _api_error(error) from error

        await record_audit(
            conn,
            ctx,
            action="template.publish",
            target_type="template",
            target_id=result.row.id,
            metadata={"name": result.row.name, "version": result.row.version},
        )

    response.status_code = 201 if result.created else 200
    return _out(result.row)


@templates_router.delete("/templates/workspace/{template_id}")
async def unpublish_template(
    template_id: str, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> WorkspaceTemplateOut:
    """Unpublish. Removes the catalog row and the stored package; already
    installed copies are untouched, because an install is a copy."""
    store = _publish_store(deps, ctx.workspace_id)
    async with _tx(deps, ctx.workspace_id) as conn:
        try:
            row = await delete_workspace_template(
                conn,
                store,
                template_id=template_id,
                actor_user_id=_actor_user_id(ctx.principal),
                actor_is_admin=authz.can("manage:templates"),
            )
        except TemplateError as error:
            raise _api_error(error) from error

        await record_audit(
            conn,
            ctx,
            action="template.unpublish",
            target_type="template",
            target_id=row.id,
            metadata={"name": row.name, "version": row.version},
        )
    return _out(row)
