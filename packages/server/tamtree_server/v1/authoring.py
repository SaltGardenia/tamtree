"""Tamtree MCP: the `/v1` authoring and workspace-management routes.

Each route here is the REST twin of one MCP tool (`tamtree_server/mcp/`), and
the MCP layer calls these handlers in-process — so a key gets exactly the same
authority, validation and audit trail whichever door it comes through. Where
the studio already does the job (draft history, test runs, skills, templates,
budgets…) the route delegates to the studio handler with the key's context
rather than restating it; what is new here is the scope each route declares and
the audit row each mutation writes (`surface` and `created_by` are added by
`record_audit` from `KEY_AUDIT_EXTRAS`).

What is deliberately *not* here (rule 6 of the plan): members and roles, GDPR
erase, workspace delete, observability export targets, guardrail or policy
changes, the audit log, minting keys, deciding approvals, and any route that
takes or returns a secret.
"""

import json
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from tamtree_kernel import FlowDefinition
from tamtree_kernel.hooks import WorkspaceContext

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.keys_api import KeyList
from tamtree_server.flows.drafts_api import DraftRevisionPage
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import (
    ApiError,
    DepsDep,
    FlowOut,
    FlowValidationApiError,
    V1AuthDep,
    V1AuthzDep,
    V1Deps,
    _audit_ctx,
    _check_skill_attachments,
    _fetch_flow,
    _flow_out,
    _tx,
    scope,
    validate_definition_for_workspace,
)

__all__ = ["authoring_v1_router"]

authoring_v1_router = APIRouter(prefix="/v1")


def _ctx(deps: V1Deps, context: WorkspaceContext | None) -> WorkspaceContext:
    """The key's context, or the injected-mode system context (tests)."""
    return _audit_ctx(deps, context)


# -- catalog -------------------------------------------------------------------


class NodeTypeDetailOut(BaseModel):
    """One node type's full manifest: params schema, ports, the credential it
    takes, and whether it touches the outside world (`side_effecting`)."""

    model_config = ConfigDict(extra="allow")

    type: str
    version: int
    display_name: str
    description: str
    category: str
    kind: str


@authoring_v1_router.get(
    "/node-types/{node_type}", dependencies=[scope("read:workspace", partial="shared")]
)
async def get_node_type(node_type: str, deps: DepsDep) -> NodeTypeDetailOut:
    from tamtree_server.plugins.api import disabled_plugins
    from tamtree_server.plugins.declarative import resolve_node_manifests

    manifests = await resolve_node_manifests(
        deps.registry, workspace_id=deps.workspace_id, engine=deps.db
    )
    manifest = manifests.get(node_type)
    disabled = await disabled_plugins(deps, deps.workspace_id)
    if manifest is None or deps.registry.node_plugins().get(node_type) in disabled:
        raise ApiError(404, "not_found", f"node type {node_type!r} is not installed here")
    dumped = manifest.model_dump(mode="json", exclude={"name"})
    return NodeTypeDetailOut(type=node_type, **dumped)


class CredentialTypesOut(BaseModel):
    items: list[dict[str, Any]]


@authoring_v1_router.get(
    "/credential-types", dependencies=[scope("read:workspace", partial="shared")]
)
async def list_credential_types_v1(deps: DepsDep) -> CredentialTypesOut:
    """Every credential type this instance knows, with its fields (names and
    which are secret — never values) and its setup steps."""
    from tamtree_server.credentials.api import list_credential_types

    page = await list_credential_types(deps)
    return CredentialTypesOut(items=[spec.model_dump(mode="json") for spec in page.items])


class TemplateEntryOut(BaseModel):
    id: str
    name: str
    title: str
    summary: str
    category: str
    integrations: list[str]
    tags: list[str]


class TemplatePageOut(BaseModel):
    items: list[TemplateEntryOut]


@authoring_v1_router.get("/templates", dependencies=[scope("read:workspace", partial="shared")])
async def list_templates_v1(
    request: Request, deps: DepsDep, context: V1AuthDep, q: str | None = None
) -> TemplatePageOut:
    """The template catalog (bundled gallery, this workspace's published
    templates, and the registry tiers the workspace turned on), filtered by
    `?q=` over name, title, summary and tags."""
    from tamtree_server.templates.api import list_catalog

    page = await list_catalog(request, _ctx(deps, context), deps)
    words = (q or "").lower().split()
    items = []
    for entry in page.items:
        haystack = " ".join(
            (entry.name, entry.title, entry.summary, entry.description, *entry.tags)
        ).lower()
        if all(word in haystack for word in words):
            items.append(
                TemplateEntryOut(
                    id=entry.id,
                    name=entry.name,
                    title=entry.title,
                    summary=entry.summary,
                    category=entry.category,
                    integrations=entry.integrations,
                    tags=entry.tags,
                )
            )
    return TemplatePageOut(items=items)


# -- flows: read the draft, validate, patch one node -------------------------------


class FlowDraftOut(BaseModel):
    """A flow's draft as an editor sees it: the definition, the draft revision
    it is at (send it back as `base_revision_id`), and the live version."""

    flow: FlowOut
    definition: dict[str, Any] | None
    revision_id: str | None
    active_version: int | None


async def _newest_revision(conn: Any, flow_id: str) -> str | None:
    row = (
        await conn.execute(
            text(
                "SELECT id FROM flow_draft_revisions WHERE flow_id = :fid ORDER BY id DESC LIMIT 1"
            ),
            {"fid": flow_id},
        )
    ).first()
    return str(row.id) if row is not None else None


@authoring_v1_router.get("/flows/{flow_id}/draft", dependencies=[scope("read:workspace")])
async def get_flow_draft(flow_id: str, deps: DepsDep) -> FlowDraftOut:
    async with _tx(deps) as conn:
        row = await _fetch_flow(conn, flow_id)
        extra = (
            await conn.execute(
                text(
                    "SELECT f.draft_definition, v.version AS active_version"
                    " FROM flows f LEFT JOIN flow_versions v ON v.id = f.active_version_id"
                    " WHERE f.id = :id"
                ),
                {"id": flow_id},
            )
        ).one()
        revision_id = await _newest_revision(conn, flow_id)
    return FlowDraftOut(
        flow=_flow_out(row),
        definition=extra.draft_definition or None,
        revision_id=revision_id,
        active_version=extra.active_version,
    )


class FlowValidateIn(BaseModel):
    definition: dict[str, Any]


class ValidationIssueOut(BaseModel):
    """One defect, with the coordinates to fix it: the node and the JSON path
    of the field, where the validator knows them."""

    message: str
    code: str | None = None
    node_id: str | None = None
    field: str | None = None
    detail: dict[str, Any] | None = None


class FlowValidateOut(BaseModel):
    valid: bool
    issues: list[ValidationIssueOut]


def _issue_out(problem: Mapping[str, Any], message: str) -> ValidationIssueOut:
    node_id = problem.get("node_id") or problem.get("node")
    field = problem.get("field") or problem.get("pointer") or problem.get("param")
    return ValidationIssueOut(
        message=message,
        code=problem.get("code") or problem.get("type"),
        node_id=str(node_id) if node_id is not None else None,
        field=str(field) if field is not None else None,
        detail=dict(problem),
    )


@authoring_v1_router.post("/flows/validate", dependencies=[scope("draft:flows", partial="shared")])
async def validate_flow_v1(body: FlowValidateIn, deps: DepsDep) -> FlowValidateOut:
    """Check a definition exactly as a save would — schema, graph, params,
    workspace references — without writing anything. A 200 either way; the
    answer is in `valid`."""
    from pydantic import ValidationError

    try:
        definition = FlowDefinition.model_validate(body.definition)
    except ValidationError as error:
        return FlowValidateOut(
            valid=False,
            issues=[
                ValidationIssueOut(
                    message=str(item["msg"]),
                    code="schema",
                    field="/".join(str(part) for part in item["loc"]),
                )
                for item in error.errors()
            ],
        )
    try:
        await validate_definition_for_workspace(
            definition, deps.registry, engine=deps.db, workspace_id=deps.workspace_id
        )
        async with _tx(deps) as conn:
            await _check_skill_attachments(conn, definition, deps.registry)
    except FlowValidationApiError as error:
        return FlowValidateOut(
            valid=False,
            issues=[
                _issue_out(issue.to_error_record().problem_details(), str(issue))
                for issue in error.issues
            ],
        )
    except ApiError as error:
        return FlowValidateOut(
            valid=False,
            issues=[ValidationIssueOut(message=error.message, code=error.code)],
        )
    return FlowValidateOut(valid=True, issues=[])


class NodePatchIn(BaseModel):
    """One node's change, merged into the **draft** (RFC 7386 merge patch: an
    object merges key by key, anything else replaces, `null` removes). The
    node's `type` cannot change — delete and add it in the full definition."""

    model_config = ConfigDict(extra="forbid")

    base_revision_id: str | None = Field(
        description="The draft revision this edit started from (`GET …/draft`). Required: "
        "a stale base is refused 409 `stale_draft` rather than overwriting a newer draft."
    )
    params_patch: dict[str, Any] = Field(default_factory=dict)
    settings: dict[str, Any] | None = None
    #: Credential slot -> credential id, merged (`null` unbinds a slot).
    credentials: dict[str, str | None] | None = None
    note: str | None = None


class NodePatchOut(BaseModel):
    flow: FlowOut
    node: dict[str, Any]
    revision_id: str | None


def merge_patch(target: Any, patch: Any) -> Any:
    """RFC 7386 JSON Merge Patch."""
    if not isinstance(patch, dict):
        return patch
    result = dict(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merge_patch(result.get(key), value)
    return result


@authoring_v1_router.patch("/flows/{flow_id}/nodes/{node_id}", dependencies=[scope("draft:flows")])
async def patch_flow_node(
    flow_id: str, node_id: str, body: NodePatchIn, deps: DepsDep, context: V1AuthDep
) -> NodePatchOut:
    """Change one node of the draft without re-sending the rest of the flow —
    the safe edit for a large definition, where re-emitting every node risks
    corrupting the ones the caller never meant to touch. The whole resulting
    definition is validated, the edit lands in Draft history (restorable), and
    nothing goes live until someone publishes."""
    from pydantic import ValidationError

    from tamtree_server.flows.draft_history import check_draft_base, record_draft_revision

    async with _tx(deps) as conn:
        await _fetch_flow(conn, flow_id)
        draft = (
            await conn.execute(
                text("SELECT draft_definition FROM flows WHERE id = :id"), {"id": flow_id}
            )
        ).scalar_one()
    if not draft:
        raise ApiError(409, "conflict", f"flow {flow_id} has no draft definition")
    nodes = list(draft.get("nodes") or [])
    index = next((i for i, node in enumerate(nodes) if node.get("id") == node_id), None)
    if index is None:
        raise ApiError(404, "not_found", f"flow {flow_id} has no node {node_id!r}")
    node = dict(nodes[index])
    node["params"] = merge_patch(node.get("params") or {}, body.params_patch)
    if body.settings is not None:
        node["settings"] = merge_patch(node.get("settings") or {}, body.settings)
    if body.credentials is not None:
        node["credentials"] = merge_patch(node.get("credentials") or {}, body.credentials)
    if "note" in body.model_fields_set:
        node["note"] = body.note
    nodes[index] = node
    candidate = {**draft, "nodes": nodes}
    try:
        definition = FlowDefinition.model_validate(candidate)
    except ValidationError as error:
        raise ApiError(
            422,
            "validation_error",
            "the patched node is not a valid flow node",
            detail=[f"{'/'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()],
        ) from error
    await validate_definition_for_workspace(
        definition, deps.registry, engine=deps.db, workspace_id=deps.workspace_id
    )
    dumped = definition.model_dump(mode="json", by_alias=True)
    async with _tx(deps) as conn:
        await _check_skill_attachments(conn, definition, deps.registry)
        await check_draft_base(conn, flow_id, body.base_revision_id)
        await record_draft_revision(
            conn,
            workspace_id=deps.workspace_id,
            flow_id=flow_id,
            definition=dumped,
            source="api",
        )
        await conn.execute(
            text(
                "UPDATE flows SET draft_definition = CAST(:definition AS jsonb),"
                " updated_at = now() WHERE id = :id AND workspace_id = :ws"
            ),
            {"definition": json.dumps(dumped), "id": flow_id, "ws": deps.workspace_id},
        )
        await record_audit(
            conn,
            _ctx(deps, context),
            action="flow.node_update",
            target_type="flow",
            target_id=flow_id,
            metadata={
                "node_id": node_id,
                "params": sorted(body.params_patch),
                "settings": body.settings is not None,
                "credentials": sorted(body.credentials or {}),
            },
        )
        row = await _fetch_flow(conn, flow_id)
        revision_id = await _newest_revision(conn, flow_id)
    patched = next(n for n in dumped["nodes"] if n["id"] == node_id)
    return NodePatchOut(flow=_flow_out(row), node=patched, revision_id=revision_id)


# -- flows: draft history -------------------------------------------------------


@authoring_v1_router.get("/flows/{flow_id}/drafts", dependencies=[scope("read:workspace")])
async def list_flow_drafts(
    flow_id: str,
    deps: DepsDep,
    context: V1AuthDep,
    limit: int = 20,
    cursor: str | None = None,
) -> DraftRevisionPage:
    """The draft's checkpoints, newest first."""
    from tamtree_server.flows.drafts_api import list_draft_revisions

    return await list_draft_revisions(
        flow_id=flow_id, ctx=_ctx(deps, context), deps=deps, limit=limit, cursor=cursor
    )


@authoring_v1_router.post(
    "/flows/{flow_id}/drafts/{revision_id}/restore", dependencies=[scope("draft:flows")]
)
async def restore_flow_draft(
    flow_id: str, revision_id: str, deps: DepsDep, context: V1AuthDep
) -> FlowOut:
    """Put a revision's whole draft back. The restore is itself a revision, so
    it can be undone; it never publishes."""
    from tamtree_server.flows.drafts_api import restore_draft_revision
    from tamtree_server.flows.studio_shared import DraftRestoreIn

    await restore_draft_revision(
        flow_id=flow_id,
        revision_id=revision_id,
        body=DraftRestoreIn(),
        ctx=_ctx(deps, context),
        deps=deps,
        edit_session=None,
    )
    async with _tx(deps) as conn:
        row = await _fetch_flow(conn, flow_id)
    return _flow_out(row)


# -- flows: test-run the draft --------------------------------------------------


class TestRunIn(BaseModel):
    """A test run of the draft. **Dry run by default**: every
    side-effecting step — an upload, a post, an HTTP write, a cloud render —
    builds its request and skips the call unless it is named in
    `allow_side_effects`. So a test on production can never post publicly or
    spend on a render by accident."""

    model_config = ConfigDict(extra="forbid")

    input: dict[str, Any] | None = None
    #: Run this step and only the upstream it needs; nothing after it runs.
    stop_after: str | None = None
    #: Steps the run does not execute take this earlier run's recorded
    #: outputs ("Test with run #X") — e.g. a past render instead of a new one.
    source_run_id: str | None = None
    #: A test case of this flow: its mocks, trigger items and variables.
    case_id: str | None = None
    #: Side-effecting step ids allowed to run for real.
    allow_side_effects: list[str] = Field(default_factory=list)
    #: `false` runs every side-effecting step for real (the studio's plain Run).
    dry_run: bool = True


class TestRunOut(BaseModel):
    run_id: str
    status: str
    plan: list[dict[str, Any]]


@authoring_v1_router.post("/flows/{flow_id}/test-run", dependencies=[scope("run:flow")])
async def test_run_flow(
    flow_id: str,
    deps: DepsDep,
    context: V1AuthDep,
    authz: V1AuthzDep,
    body: TestRunIn | None = None,
) -> TestRunOut:
    """Run the **draft** — not the published version — behind the same budget
    and concurrency gates as any run. Returns at once with the run id and the
    plan (which steps run, which are pinned or recorded, which are dry); poll
    `GET /v1/runs/{id}` and `…/steps` for the result."""
    from tamtree_server.flows.draft_test_api import StudioTestRunIn, test_run

    body = body or TestRunIn()
    studio_body = StudioTestRunIn(
        input=body.input,
        start_node_id=body.stop_after,
        scope="step" if body.stop_after else None,
        source_run_id=body.source_run_id,
        case_id=body.case_id,
        dry_run=body.dry_run,
        live=list(body.allow_side_effects),
    )
    ctx = _ctx(deps, context)
    started = await test_run(flow_id=flow_id, ctx=ctx, deps=deps, authz=authz, body=studio_body)
    async with _tx(deps) as conn:
        await record_audit(
            conn,
            ctx,
            action="run.trigger",
            target_type="flow",
            target_id=flow_id,
            metadata={
                "run_id": started.id,
                "trigger": "test",
                "dry_run": body.dry_run,
                "allow_side_effects": body.allow_side_effects,
            },
        )
    return TestRunOut(
        run_id=started.id,
        status=started.status,
        plan=[step.model_dump(mode="json") for step in started.plan],
    )


# -- assets: the history an agent remembers by ------------------------------------


class AssetMetaOut(BaseModel):
    """An asset's metadata — never its bytes (fetch those with
    `GET /v1/assets/{id}/content` where a run reaches it)."""

    id: str
    name: str
    kind: str
    mime_type: str
    size_bytes: int
    metadata: dict[str, Any]
    created_by_run_id: str | None
    created_at: datetime


class AssetMetaPage(BaseModel):
    items: list[AssetMetaOut]


@authoring_v1_router.get("/assets", dependencies=[scope("read:assets")])
async def list_assets_v1(
    deps: DepsDep,
    tag: Annotated[list[str] | None, Query()] = None,
    kind: str | None = None,
    q: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AssetMetaPage:
    from tamtree_server.workspace_assets import service as assets_service

    if kind is not None and kind not in assets_service.ASSET_KINDS:
        raise ApiError(422, "validation_error", f"unknown kind {kind!r}")
    async with _tx(deps) as conn:
        records = await assets_service.list_assets(
            conn,
            deps.workspace_id,
            kind=kind,
            source=None,
            tags=tag,
            name_query=q,
            created_after=None,
            created_before=None,
            run_id=None,
            order="newest",
            limit=limit,
            offset=0,
        )
    return AssetMetaPage(
        items=[
            AssetMetaOut(
                id=str(record.id),
                name=record.name,
                kind=record.kind,
                mime_type=record.mime_type,
                size_bytes=int(record.size_bytes),
                metadata=dict(record.metadata or {}),
                created_by_run_id=(
                    str(record.created_by_run_id) if record.created_by_run_id else None
                ),
                created_at=record.created_at,
            )
            for record in records
        ]
    )


# -- templates: install with existing credentials ---------------------------------


class TemplateInstallIn(BaseModel):
    """Exactly one source (`gallery`, `url`, `data_base64`, `workspace` or
    `registry`). `bindings` maps each credential slot to a credential that
    already exists here — no secret ever travels in this body."""

    model_config = ConfigDict(extra="forbid")

    gallery: str | None = None
    url: str | None = None
    data_base64: str | None = None
    workspace: str | None = None
    registry: str | None = None
    mode: Literal["install", "promote"] = "install"
    bindings: dict[str, str] = Field(default_factory=dict)
    models: dict[str, str] = Field(default_factory=dict)
    #: Required when the package can reach external endpoints or use
    #: credentials (the studio's consent step); the refusal lists what.
    acknowledged_grants: bool = False


class SlotNeedOut(BaseModel):
    slot: str
    type: str
    setup_url: str


class TemplateInstallOut(BaseModel):
    """`installed: false` means nothing was written: some credential slot has
    no credential here yet. Hand each `needs_credentials[].setup_url` to a
    person, then call again with the new credentials in `bindings`."""

    installed: bool
    install_id: str | None = None
    flows: dict[str, str] = Field(default_factory=dict)
    updated: list[str] = Field(default_factory=list)
    bound: dict[str, str]
    needs_credentials: list[SlotNeedOut]


def credential_setup_url(type_: str, name: str | None = None) -> str:
    query = {"type": type_} | ({"name": name} if name else {})
    return f"{Settings().public_url.rstrip('/')}/credentials/new?{urlencode(query)}"


@authoring_v1_router.post("/templates/install", dependencies=[scope("draft:flows")])
async def install_template_v1(
    body: TemplateInstallIn, request: Request, deps: DepsDep, context: V1AuthDep
) -> TemplateInstallOut:
    """Install (or, `mode: promote`, re-deploy) a template. Flows land as
    drafts; nothing is published. Each binding's credential must exist here and
    be of the slot's type; a slot with no binding (and none from an earlier
    install) stops the install and comes back with a setup link. A used model
    slot must be bound in `models` to a profile id (`GET /v1/models`)."""
    from tamtree_server.templates.api import (
        ImportRequest,
        InspectRequest,
        import_template,
        inspect_template,
    )

    ctx = _ctx(deps, context)
    source = body.model_dump(include={"gallery", "url", "data_base64", "workspace", "registry"})
    inspected = await inspect_template(InspectRequest(**source, mode=body.mode), request, ctx, deps)
    slots = {slot.slot: slot.type for slot in inspected.credentials}
    unknown = sorted(set(body.bindings) - set(slots))
    if unknown:
        raise ApiError(422, "validation_error", f"the package has no credential slot {unknown}")
    if body.bindings:
        async with _tx(deps) as conn:
            rows = (
                await conn.execute(
                    text("SELECT id, type FROM credentials WHERE id = ANY(CAST(:ids AS uuid[]))"),
                    {"ids": list(body.bindings.values())},
                )
            ).all()
        types = {str(row.id): str(row.type) for row in rows}
        for slot, credential_id in body.bindings.items():
            found = types.get(credential_id)
            if found is None:
                raise ApiError(404, "not_found", f"credential {credential_id} not found")
            if found != slots[slot]:
                raise ApiError(
                    422,
                    "validation_error",
                    f"slot {slot!r} takes a {slots[slot]!r} credential, not {found!r}",
                )
    bound = dict(body.bindings)
    for slot, credential_id in inspected.previous_bindings.credentials.items():
        bound.setdefault(slot, credential_id)
    needs = [
        SlotNeedOut(slot=slot, type=type_, setup_url=credential_setup_url(type_, slot))
        for slot, type_ in sorted(slots.items())
        if slot not in bound
    ]
    if needs:
        # The installer refuses an unbound slot outright (`mapping_incomplete`),
        # so say which ones and how to fill them instead of failing.
        return TemplateInstallOut(installed=False, bound=bound, needs_credentials=needs)
    imported = await import_template(
        ImportRequest(
            **source,
            mode=body.mode,
            credentials=bound,
            models=body.models,
            acknowledged_grants=body.acknowledged_grants,
        ),
        request,
        ctx,
        deps,
    )
    return TemplateInstallOut(
        installed=True,
        install_id=imported.install_id,
        flows=imported.flows,
        updated=imported.updated,
        bound=bound,
        needs_credentials=[],
    )


# -- skills -----------------------------------------------------------------------
#
# The `/v1` skill shapes are declared here rather than reused from `skills_api`:
# that module imports `tamtree_ai` at load, and nothing the API imports at boot
# may (the kernel boots with no plugin packages installed).


class SkillOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    description: str
    content_md: str
    version: int
    skill_version_id: str
    #: `clean`, `flagged` or `quarantined`: an agent may attach the skill only
    #: once its scan passes.
    scan_status: str
    scan_findings: list[dict[str, Any]]
    created_at: datetime
    updated_at: datetime


class SkillPage(BaseModel):
    items: list[SkillOut]


class SkillImportOut(BaseModel):
    created: list[str]
    updated: list[str]
    items: list[SkillOut]


def _skill(studio_skill: Any) -> SkillOut:
    return SkillOut.model_validate(studio_skill.model_dump(mode="json"))


@authoring_v1_router.get("/skills", dependencies=[scope("read:workspace", partial="shared")])
async def list_skills_v1(deps: DepsDep, context: V1AuthDep) -> SkillPage:
    from tamtree_server.skills.api import list_skills

    page = await list_skills(ctx=_ctx(deps, context), deps=deps)
    return SkillPage(items=[_skill(item) for item in page.items])


@authoring_v1_router.get("/skills/{skill_id}", dependencies=[scope("read:workspace")])
async def get_skill_v1(skill_id: str, deps: DepsDep, context: V1AuthDep) -> SkillOut:
    from tamtree_server.skills.api import list_skills

    page = await list_skills(ctx=_ctx(deps, context), deps=deps)
    found = next((s for s in page.items if s.id == skill_id), None)
    if found is None:
        raise ApiError(404, "not_found", f"skill {skill_id} not found")
    return _skill(found)


class SkillWriteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_md: str = Field(min_length=1)


async def _audit_skill(
    deps: V1Deps, context: WorkspaceContext | None, action: str, skill: SkillOut
) -> None:
    async with _tx(deps) as conn:
        await record_audit(
            conn,
            _ctx(deps, context),
            action=action,
            target_type="skill",
            target_id=str(skill.id),
            metadata={"name": skill.name, "scan_status": skill.scan_status},
        )


@authoring_v1_router.post("/skills", status_code=201, dependencies=[scope("write:skills")])
async def create_skill_v1(body: SkillWriteIn, deps: DepsDep, context: V1AuthDep) -> SkillOut:
    """Create a skill from its markdown. It is scanned and quarantined exactly
    as a studio-made one is; an agent can attach it once the scan passes."""
    from tamtree_server.skills.api import SkillCreate, create_skill

    created = _skill(
        await create_skill(
            SkillCreate(content_md=body.content_md, origin="inline"), _ctx(deps, context), deps
        )
    )
    await _audit_skill(deps, context, "skill.create", created)
    return created


@authoring_v1_router.patch("/skills/{skill_id}", dependencies=[scope("write:skills")])
async def update_skill_v1(
    skill_id: str, body: SkillWriteIn, deps: DepsDep, context: V1AuthDep
) -> SkillOut:
    """A new version of the skill (the old one stays in its history)."""
    from tamtree_server.skills.api import SkillUpdate, update_skill

    updated = _skill(
        await update_skill(
            skill_id, SkillUpdate(content_md=body.content_md), _ctx(deps, context), deps
        )
    )
    await _audit_skill(deps, context, "skill.update", updated)
    return updated


class SkillImportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = "git"
    config: dict[str, Any] = Field(default_factory=dict)
    credential_id: str = Field(default="", max_length=100)


@authoring_v1_router.post(
    "/skills/import-source", status_code=201, dependencies=[scope("write:skills")]
)
async def import_skills_v1(
    body: SkillImportIn, deps: DepsDep, context: V1AuthDep
) -> SkillImportOut:
    """Import skills from a source (v1: a git repository). Every document goes
    through the same scan and quarantine as a hand-made skill."""
    from tamtree_server.skills.api import SkillImportBody, import_skills_from_source

    imported = await import_skills_from_source(
        SkillImportBody(**body.model_dump()), _ctx(deps, context), deps
    )
    async with _tx(deps) as conn:
        await record_audit(
            conn,
            _ctx(deps, context),
            action="skill.import",
            target_type="skill",
            metadata={
                "source": body.source,
                "created": imported.created,
                "updated": imported.updated,
            },
        )
    return SkillImportOut(
        created=imported.created,
        updated=imported.updated,
        items=[_skill(item) for item in imported.items],
    )


# -- credentials: metadata and setup links, never secrets ---------------------------


class CredentialMetaOut(BaseModel):
    id: str
    name: str
    type: str
    auth_kind: str | None = None
    has_secret: bool
    oauth_status: str | None = None
    setup_pending: str | None = None
    created_at: datetime
    updated_at: datetime


class CredentialMetaPage(BaseModel):
    items: list[CredentialMetaOut]


@authoring_v1_router.get("/credentials", dependencies=[scope("read:workspace", partial="shared")])
async def list_credentials_v1(deps: DepsDep, context: V1AuthDep) -> CredentialMetaPage:
    """Every credential's metadata: name, type, whether a secret is stored and
    whether its setup is finished. No field value of any kind is returned."""
    from tamtree_server.credentials.api import list_credentials

    page = await list_credentials(_ctx(deps, context), deps)
    return CredentialMetaPage(
        items=[
            CredentialMetaOut(**item.model_dump(include=set(CredentialMetaOut.model_fields)))
            for item in page.items
        ]
    )


class CredentialSetupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(min_length=1, max_length=100)
    name: str | None = Field(default=None, max_length=200)


class CredentialSetupOut(BaseModel):
    """Where a person finishes the credential. The secret is typed (or the
    OAuth consent given) in the studio, never through this API — open the link,
    then poll `GET /v1/credentials` for the new one."""

    type: str
    setup_url: str
    message: str


@authoring_v1_router.post("/credentials/setup", dependencies=[scope("write:credentials")])
async def begin_credential_setup(
    body: CredentialSetupIn, deps: DepsDep, context: V1AuthDep
) -> CredentialSetupOut:
    from tamtree_server.credentials.builtin_types import merged_credential_types

    types = merged_credential_types(deps.registry)
    if body.type not in types:
        raise ApiError(
            422,
            "validation_error",
            f"unknown credential type {body.type!r}",
            detail={"known": sorted(types)},
        )
    url = credential_setup_url(body.type, body.name)
    async with _tx(deps) as conn:
        await record_audit(
            conn,
            _ctx(deps, context),
            action="credential.setup_link",
            target_type="credential",
            metadata={"type": body.type, "name": body.name},
        )
    return CredentialSetupOut(
        type=body.type,
        setup_url=url,
        message=(
            "Open this link in the Tamtree studio to enter the secret or sign in. "
            "Never paste a secret into the chat."
        ),
    )


class CredentialTestOut(BaseModel):
    ok: bool
    message: str
    latency_ms: int


@authoring_v1_router.post(
    "/credentials/{credential_id}/test", dependencies=[scope("write:credentials")]
)
async def test_credential_v1(
    credential_id: str, deps: DepsDep, context: V1AuthDep
) -> CredentialTestOut:
    from tamtree_server.credentials.api import test_credential

    result = await test_credential(credential_id, _ctx(deps, context), deps)
    return CredentialTestOut(**result.model_dump())


@authoring_v1_router.delete(
    "/credentials/{credential_id}", status_code=204, dependencies=[scope("write:credentials")]
)
async def delete_credential_v1(credential_id: str, deps: DepsDep, context: V1AuthDep) -> Response:
    """Delete a credential. Refused 409 while an MCP server or a skill depends
    on it — there is no `force` here; that stays a studio decision."""
    from tamtree_server.credentials.api import _check_uuid, delete_credential

    _check_uuid(credential_id, "credential")
    ctx = _ctx(deps, context)
    await delete_credential(credential_id, ctx, deps, force=False)
    async with _tx(deps) as conn:
        await record_audit(
            conn, ctx, action="credential.delete", target_type="credential", target_id=credential_id
        )
    return Response(status_code=204)


# -- settings: the allow-list ---------------------------------------------------------


class ModelRefOut(BaseModel):
    id: str
    name: str
    provider: str
    model: str


class PluginStateOut(BaseModel):
    name: str
    enabled: bool
    node_count: int


class SettingsOut(BaseModel):
    """The settings an agent may read: the budget, the default chat model and
    which plugins are on. Members, roles, policies, guardrails and export
    targets are not exposed here (or anywhere on `/v1`)."""

    budget: dict[str, Any] | None
    default_model: ModelRefOut | None
    plugins: list[PluginStateOut]


@authoring_v1_router.get("/settings", dependencies=[scope("read:workspace", partial="shared")])
async def get_settings_v1(deps: DepsDep, context: V1AuthDep) -> SettingsOut:
    from tamtree_server.models.api import list_profiles
    from tamtree_server.models.budgets_api import get_budget
    from tamtree_server.plugins.api import list_plugins

    ctx = _ctx(deps, context)
    budget = await get_budget(ctx, deps)
    profiles = await list_profiles(ctx, deps, modality="chat")
    plugins = await list_plugins(ctx, deps)
    default = next((p for p in profiles.items if p.is_default), None)
    return SettingsOut(
        budget=budget.budget.model_dump(mode="json") if budget.budget else None,
        default_model=(
            ModelRefOut(
                id=default.id, name=default.name, provider=default.provider, model=default.model
            )
            if default
            else None
        ),
        plugins=[
            PluginStateOut(name=p.name, enabled=p.enabled, node_count=p.node_count)
            for p in plugins.items
        ],
    )


class BudgetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    monthly_limit_usd: float = Field(gt=0)
    enabled: bool = True
    warn_threshold_pct: int | None = Field(default=None, ge=1, le=100)


@authoring_v1_router.put("/budgets", dependencies=[scope("write:settings")])
async def put_budget_v1(body: BudgetIn, deps: DepsDep, context: V1AuthDep) -> dict[str, Any]:
    """Set the workspace's monthly spend cap. Runs are refused (402) once it
    is spent."""
    from decimal import Decimal

    from tamtree_server.models.budgets_api import BudgetPut, put_budget

    ctx = _ctx(deps, context)
    envelope = await put_budget(
        BudgetPut(
            monthly_limit_usd=Decimal(str(body.monthly_limit_usd)),
            enabled=body.enabled,
            warn_threshold_pct=body.warn_threshold_pct,
        ),
        ctx,
        deps,
    )
    async with _tx(deps) as conn:
        await record_audit(
            conn,
            ctx,
            action="budget.update",
            target_type="budget",
            metadata=body.model_dump(),
        )
    return envelope.model_dump(mode="json")


class ModelPageOut(BaseModel):
    items: list[dict[str, Any]]


@authoring_v1_router.get("/models", dependencies=[scope("read:workspace", partial="shared")])
async def list_models_v1(
    deps: DepsDep, context: V1AuthDep, modality: str | None = None
) -> ModelPageOut:
    """The workspace's model profiles (provider, model, default flag). A
    profile's key is reported only as `has_credential`."""
    from tamtree_server.models.api import list_profiles

    page = await list_profiles(_ctx(deps, context), deps, modality=modality)
    return ModelPageOut(items=[p.model_dump(mode="json") for p in page.items])


class DefaultModelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile_id: str


@authoring_v1_router.put("/models/default", dependencies=[scope("write:settings")])
async def set_default_model_v1(
    body: DefaultModelIn, deps: DepsDep, context: V1AuthDep
) -> ModelRefOut:
    """Make a chat profile the workspace default (what a step with no model
    named falls back to)."""
    from tamtree_server.models.api import ModelProfileUpdate, update_profile

    ctx = _ctx(deps, context)
    profile = await update_profile(body.profile_id, ModelProfileUpdate(is_default=True), ctx, deps)
    async with _tx(deps) as conn:
        await record_audit(
            conn,
            ctx,
            action="model.default_set",
            target_type="model_profile",
            target_id=body.profile_id,
            metadata={"name": profile.name},
        )
    return ModelRefOut(
        id=profile.id, name=profile.name, provider=profile.provider, model=profile.model
    )


class PluginEnabledIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


@authoring_v1_router.patch("/plugins/{plugin_name}", dependencies=[scope("write:settings")])
async def set_plugin_enabled_v1(
    plugin_name: str, body: PluginEnabledIn, deps: DepsDep, context: V1AuthDep
) -> PluginStateOut:
    from tamtree_server.plugins.api import PluginPatch, patch_plugin

    ctx = _ctx(deps, context)
    plugin = await patch_plugin(plugin_name, PluginPatch(enabled=body.enabled), ctx, deps)
    async with _tx(deps) as conn:
        await record_audit(
            conn,
            ctx,
            action="plugin.toggle",
            target_type="plugin",
            target_id=plugin_name,
            metadata={"enabled": body.enabled},
        )
    return PluginStateOut(name=plugin.name, enabled=plugin.enabled, node_count=plugin.node_count)


# -- keys: list and revoke, never mint ---------------------------------------------------


@authoring_v1_router.get("/keys", dependencies=[scope("manage:keys")])
async def list_keys_v1(deps: DepsDep) -> KeyList:
    """This workspace's API keys — name, prefix, scopes, owner, expiry, last
    use. Never a token or a hash. Keys are minted only in the studio."""
    from tamtree_server.auth.keys_api import _KEY_COLUMNS, key_out

    async with _tx(deps) as conn:
        rows = (
            await conn.execute(
                text(f"SELECT {_KEY_COLUMNS} FROM api_keys ORDER BY created_at DESC")
            )
        ).all()
    return KeyList(items=[key_out(row) for row in rows])


class ApiKeyIdentityOut(BaseModel):
    """The calling key itself. Never its token or hash."""

    id: str
    name: str
    prefix: str
    #: What the key was minted with. `scopes` on `ApiKeySelfOut` is what it holds now.
    declared_scopes: list[str]
    #: The user who minted it; the key never holds more than they do now.
    created_by: str | None
    created_at: datetime
    expires_at: datetime | None


class ApiKeyScopeHeldOut(BaseModel):
    scope: str
    #: `workspace`: on every resource in the workspace. `projects`: on the
    #: projects in `project_ids` only, so listings are filtered to them.
    held: Literal["workspace", "projects"]
    project_ids: list[str] = Field(default_factory=list)


class ApiKeySelfOut(BaseModel):
    workspace_id: str
    key: ApiKeyIdentityOut
    #: The API-key scopes the key holds now, in catalogue order: its declared
    #: scopes narrowed to its creator's current grants. Includes the scopes an
    #: application extension adds, when one is installed.
    scopes: list[ApiKeyScopeHeldOut]


@authoring_v1_router.get("/me")
async def read_me(request: Request, deps: DepsDep, context: V1AuthDep) -> ApiKeySelfOut:
    """The calling key: its workspace, identity, expiry and what it may do.

    Any key may call it, whatever its scopes, so it declares none (exempt in
    the scope-collection test): a key can always read itself. A client uses it
    to show or skip what the key cannot do; `/v1/mcp` filters `tools/list`
    with it."""
    from tamtree_server.auth.authz import Authz
    from tamtree_server.auth.permissions import api_scopes

    authz = getattr(request.state, "authz", None)
    if context is None or not isinstance(authz, Authz):
        # Injected mode (tests, kernel smoke) has no key to describe.
        raise ApiError(401, "unauthorized", "missing Authorization: Bearer API key")
    prefix = context.principal.removeprefix("api_key:")
    async with _tx(deps) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT id, name, prefix, scopes, created_by, created_at, expires_at"
                    " FROM api_keys WHERE prefix = :prefix AND revoked_at IS NULL"
                ),
                {"prefix": prefix},
            )
        ).first()
    if row is None:  # revoked between the gate and here
        raise ApiError(401, "unauthorized", "unknown or revoked API key")
    grants = authz.grants
    scopes: list[ApiKeyScopeHeldOut] = []
    for name in api_scopes():
        if name in grants.workspace:
            scopes.append(ApiKeyScopeHeldOut(scope=name, held="workspace"))
            continue
        projects = sorted(pid for pid, names in grants.by_project.items() if name in names)
        if projects:
            scopes.append(ApiKeyScopeHeldOut(scope=name, held="projects", project_ids=projects))
    return ApiKeySelfOut(
        workspace_id=context.workspace_id,
        key=ApiKeyIdentityOut(
            id=str(row.id),
            name=row.name,
            prefix=row.prefix,
            declared_scopes=list(row.scopes),
            created_by=str(row.created_by) if row.created_by is not None else None,
            created_at=row.created_at,
            expires_at=row.expires_at,
        ),
        scopes=scopes,
    )


@authoring_v1_router.delete("/keys/{key_id}", status_code=204, dependencies=[scope("manage:keys")])
async def revoke_key_v1(key_id: str, deps: DepsDep, context: V1AuthDep) -> Response:
    """Revoke a key. It stops verifying on its next request. Revoking the key
    making this call is allowed — it is the panic button."""
    from tamtree_server.auth.keys_api import revoke_key

    try:
        uuid.UUID(key_id)
    except ValueError as error:
        raise ApiError(422, "validation_error", "key_id must be a UUID") from error
    return await revoke_key(key_id, deps, _ctx(deps, context))
