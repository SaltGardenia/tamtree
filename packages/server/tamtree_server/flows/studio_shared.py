"""Studio flow surface: the models and helpers its route modules share."""

import contextlib
import json
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import Header, Request
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import (
    TQ_CREW,
    TQ_DEFAULT,
)
from tamtree_engine.activities.pipeline import (
    CREW_NODE_TYPES,
    LOOP_NODE_TYPES,
    SUBFLOW_NODE_TYPES,
    SUBWORKFLOW_TRIGGER_TYPES,
)
from tamtree_kernel import FlowDefinition, WorkspaceContext
from tamtree_plugin_sdk import Item

from tamtree_server.agents.crew_member_agents import materialize_blank_members
from tamtree_server.audit.writer import record_audit
from tamtree_server.code.packages import sync_code_packages
from tamtree_server.code.run import (
    variable_defaults,
)
from tamtree_server.flows.draft_history import DraftSource, record_draft_revision
from tamtree_server.flows.edit_lock import (
    SESSION_HEADER,
    EditLock,
    check_edit_lock,
)
from tamtree_server.platform.deps import workspace_tx
from tamtree_server.platform.ratelimit import KeyLimits, RateLimited
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import (
    ApiError,
    V1Deps,
    _check_skill_attachments,
    validate_definition_for_workspace,
)

_tx = workspace_tx


class FlowTagOut(BaseModel):
    id: str
    name: str


class EditLockHolder(BaseModel):
    user_id: str
    name: str | None = None


class EditLockOut(BaseModel):
    """Who holds a flow's edit lock. `held` says whether
    the *calling* tab does (on the lock routes; on `GET /flows/{id}` it reads
    the `X-Tamtree-Edit-Session` header when one is sent). `stale` means the
    holder stopped renewing: anyone may take over."""

    held: bool
    holder: EditLockHolder | None = None
    acquired_at: datetime | None = None
    renewed_at: datetime | None = None
    stale: bool = False


def _edit_lock_out(lock: EditLock | None, *, held: bool) -> EditLockOut:
    if lock is None:
        return EditLockOut(held=held)
    return EditLockOut(
        held=held,
        holder=EditLockHolder(user_id=lock.user_id, name=lock.user_name),
        acquired_at=lock.acquired_at,
        renewed_at=lock.renewed_at,
        stale=lock.stale,
    )


#: The editor tab's session id. Absent on writes that have no editor tab.
EditSessionDep = Annotated[str | None, Header(alias=SESSION_HEADER, max_length=100)]


class StudioFlowSummary(BaseModel):
    """A flow as a list shows it: everything `StudioFlowOut` carries except the
    draft definition, which can be large and which no list renders. The
    list's one use of it, the step count, is sent as `step_count`.

    `publish_status` reflects the latest version's promotion state:
    `idle` (published/none), `pending_gate` (a publish is running its gate),
    or `blocked` (the last publish attempt failed its gate). The per-suite
    breakdown lives on `GET /flows/{id}/publish-status`."""

    id: str
    name: str
    flow_type: Literal["pipeline", "crew"]  # the flow_kind enum
    #: Nodes in the draft (0 before the first save).
    step_count: int = 0
    published_version: int
    is_active: bool
    publish_status: Literal["idle", "pending_gate", "blocked"] = "idle"
    # Does this flow carry a Sub-workflow Trigger, i.e. can a parent
    # run it as a Run Sub-workflow target or a Loop body? Read from the
    # published definition when there is one, else the draft (see `_FLOW_SELECT`).
    has_subworkflow_trigger: bool = False
    # Workflow-v3 phase 2: the ids of the flows this one runs as children
    # (Loop bodies, Run Sub-workflow targets, Crews), so `/flows` can nest them
    # under their parent. Draft-first, deliberately unlike the flag above — see
    # `_SUB_WORKFLOW_IDS`. Ids of deleted flows are not filtered out here; the
    # listing tolerates a dangling id rather than paying for a join.
    sub_workflow_ids: list[str] = []
    # Origin of an installed template flow. None for hand-built drafts
    # and for imports that predate `template_installs`. Sibling flows that
    # share `template_install_id` nest together on `/flows`.
    template_install_id: str | None = None
    template_package_name: str | None = None
    folder_id: str | None = None  # flow organization
    description: str | None = None  # EntityCard's description slot (listing conformance)
    tags: list[FlowTagOut] = []
    # "code" ⇒ compiled from a code project; the editor shows a banner and
    # requires an explicit override before saving hand-edits. None = studio-managed.
    managed_by: Literal["code"] | None = None
    created_at: datetime
    updated_at: datetime
    #: The flow's edit lock — on `GET /flows/{id}` only; `None` elsewhere.
    edit_lock: EditLockOut | None = None
    #: The newest draft revision — what an editor's next save names as its
    #: `base_revision_id`. `None` before the flow's first recorded write.
    draft_revision_id: str | None = None


class StudioFlowOut(StudioFlowSummary):
    """A flow as the editor sees it: the summary plus the mutable draft, the
    published version number (0 = never published) for the eval-gate status
    line and the activation state for the Active toggle."""

    definition: dict[str, Any] | None


class DraftRestoreIn(BaseModel):
    # A restore is a hand edit: a code-managed flow needs the override.
    override_managed: bool = False


# A flow is callable as a sub-workflow (Run Sub-workflow's target,
# a Loop's body) only if it carries a Sub-workflow Trigger — the same test
# `stage_subflow_input`/`stage_loop_iteration` apply to the child before they
# start it. Computing it here is what lets the editor's picker offer only the
# flows that can actually run, instead of letting the author pick any pipeline
# and learn at run time. Node type names are code constants, never user input,
# so inlining them as literals carries no injection surface — and keeping them
# out of the bind params leaves every `_FLOW_SELECT` caller's params dict alone.
_SUBFLOW_TRIGGER_LITERALS = ", ".join(f"'{name}'" for name in sorted(SUBWORKFLOW_TRIGGER_TYPES))


# The *published* definition is what a parent actually loads and runs, so that
# is what the flag reports; an unpublished flow is judged by its draft instead,
# so a body still being built shows up in the picker as "publish first" rather
# than vanishing from it. `jsonb_typeof` guards a definition whose `nodes` is
# missing or malformed — `jsonb_array_elements` errors on a non-array.
_SUBFLOW_DEFINITION = "COALESCE(v.definition, f.draft_definition)"


_HAS_SUBWORKFLOW_TRIGGER = (
    " EXISTS (SELECT 1 FROM jsonb_array_elements("
    f"   CASE WHEN jsonb_typeof({_SUBFLOW_DEFINITION} -> 'nodes') = 'array'"
    f"        THEN {_SUBFLOW_DEFINITION} -> 'nodes' ELSE '[]'::jsonb END) AS node(value)"
    f"  WHERE node.value ->> 'type' IN ({_SUBFLOW_TRIGGER_LITERALS}))"
    " AS has_subworkflow_trigger,"
)


# Workflow-v3 phase 2: which flows this one runs as children, so `/flows`
# can nest a loop body under the flow that owns it instead of listing it as an
# indistinguishable sibling. Derived rather than stored for the same reason the
# flag above is: a `parent_flow_id` column would need a backfill plus a hook in
# every create/update/duplicate/rollback/import path, and would still drift on
# whichever path was missed. This cannot drift — it *is* the definition.
_CHILD_FLOW_NODE_LITERALS = ", ".join(
    f"'{name}'" for name in sorted(CREW_NODE_TYPES | SUBFLOW_NODE_TYPES | LOOP_NODE_TYPES)
)


# Deliberately **draft-first**, the opposite of `_HAS_SUBWORKFLOW_TRIGGER` above.
# The flag answers "what would run", so it reads the published definition; this
# answers "what is the author building", and the listing must nest a Loop added
# five minutes ago and not yet published. `NULLIF` treats the `'{}'` seed as
# "no draft yet" — the same reading `_flow_out` gives it — and falls back to the
# published definition so a code-managed flow with no studio draft still nests.
_SUBFLOW_PARENT_DEFINITION = "COALESCE(NULLIF(f.draft_definition, '{}'::jsonb), v.definition)"


# The child's id lives under `crew_flow_id` for a Crew step and `flow_id` for
# Loop and Sub-workflow; `COALESCE` takes whichever the node carries. `DISTINCT`
# because one parent may run the same child from several steps and the listing
# wants the set, not the multiset; `ORDER BY` so the array is stable across
# reads and a test can assert it literally.
_SUB_WORKFLOW_IDS = (
    " (SELECT COALESCE(jsonb_agg(DISTINCT child.id ORDER BY child.id), '[]'::jsonb)"
    "  FROM jsonb_array_elements("
    f"   CASE WHEN jsonb_typeof({_SUBFLOW_PARENT_DEFINITION} -> 'nodes') = 'array'"
    f"        THEN {_SUBFLOW_PARENT_DEFINITION} -> 'nodes' ELSE '[]'::jsonb END) AS node(value)"
    "  CROSS JOIN LATERAL (SELECT COALESCE(node.value -> 'params' ->> 'flow_id',"
    "    node.value -> 'params' ->> 'crew_flow_id') AS id) AS child"
    f"  WHERE node.value ->> 'type' IN ({_CHILD_FLOW_NODE_LITERALS})"
    "    AND child.id IS NOT NULL) AS sub_workflow_ids,"
)


#: The draft's node count, computed where the definition is, so a list
#: need not ship the definition to count it.
_STEP_COUNT = (
    "(CASE WHEN jsonb_typeof(f.draft_definition->'nodes') = 'array'"
    " THEN jsonb_array_length(f.draft_definition->'nodes') ELSE 0 END)"
)


_FLOW_SELECT = (
    "SELECT f.id, f.name, f.flow_type, f.draft_definition, f.task_queue, f.is_active,"
    f" {_STEP_COUNT} AS step_count,"
    " f.created_at, f.updated_at, f.folder_id, f.description,"
    " COALESCE(v.version, 0) AS published_version,"
    " (SELECT lv.status FROM flow_versions lv WHERE lv.flow_id = f.id"
    "  ORDER BY lv.version DESC LIMIT 1) AS latest_status,"
    f"{_HAS_SUBWORKFLOW_TRIGGER}"
    f"{_SUB_WORKFLOW_IDS}"
    " origin.template_install_id, origin.template_package_name,"
    " (SELECT COALESCE(jsonb_agg(jsonb_build_object('id', t.id, 'name', t.name)"
    "   ORDER BY t.name), '[]'::jsonb) FROM flow_tags ft JOIN tags t ON t.id = ft.tag_id"
    "  WHERE ft.flow_id = f.id) AS tags, f.managed_by,"
    " (SELECT d.id FROM flow_draft_revisions d WHERE d.flow_id = f.id"
    "  ORDER BY d.id DESC LIMIT 1) AS draft_revision_id"
    " FROM flows f LEFT JOIN flow_versions v ON v.id = f.active_version_id"
    " LEFT JOIN LATERAL ("
    "  SELECT ti.id AS template_install_id, ti.package_name AS template_package_name"
    "  FROM template_install_resources tir"
    "  JOIN template_installs ti ON ti.id = tir.install_id"
    "  WHERE tir.resource_id = f.id AND tir.kind = 'Flow'"
    "    AND tir.workspace_id = f.workspace_id"
    "  ORDER BY tir.created_at DESC LIMIT 1"
    ") origin ON true"
)


def _publish_status(latest_status: str | None) -> Literal["idle", "pending_gate", "blocked"]:
    """Map the latest version's row status to the editor's publish banner."""
    if latest_status == "pending_gate":
        return "pending_gate"
    if latest_status == "blocked":
        return "blocked"
    return "idle"


def _flow_routing(definition: FlowDefinition) -> tuple[str, str]:
    """Crews route to tq-crew; pipelines to tq-default."""
    flow_type = definition.flow_type
    task_queue = TQ_CREW if flow_type == "crew" else TQ_DEFAULT
    return flow_type, task_queue


def _flow_out(row: Any) -> StudioFlowOut:
    draft = row.draft_definition or None
    return StudioFlowOut(
        **_flow_summary(row).model_dump(),
        definition=draft if draft else None,  # '{}' seed reads as "no draft yet"
    )


def _flow_summary(row: Any) -> StudioFlowSummary:
    return StudioFlowSummary(
        id=str(row.id),
        name=row.name,
        flow_type=row.flow_type,
        step_count=int(row.step_count or 0),
        published_version=row.published_version,
        is_active=row.is_active,
        publish_status=_publish_status(getattr(row, "latest_status", None)),
        has_subworkflow_trigger=bool(row.has_subworkflow_trigger),
        sub_workflow_ids=[str(child) for child in (row.sub_workflow_ids or [])],
        template_install_id=(
            str(row.template_install_id)
            if getattr(row, "template_install_id", None) is not None
            else None
        ),
        template_package_name=getattr(row, "template_package_name", None),
        folder_id=str(row.folder_id) if row.folder_id is not None else None,
        description=row.description,
        tags=[FlowTagOut(id=str(t["id"]), name=t["name"]) for t in row.tags],
        managed_by=row.managed_by,
        draft_revision_id=str(row.draft_revision_id) if row.draft_revision_id else None,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _fetch_flow(conn: AsyncConnection, workspace_id: str, flow_id: str) -> Any:
    row = (
        await conn.execute(
            text(f"{_FLOW_SELECT} WHERE f.id = :id AND f.workspace_id = :ws"),
            {"id": flow_id, "ws": workspace_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"flow {flow_id} not found")
    return row


async def _guard_draft_write(
    conn: AsyncConnection,
    current: Any,
    definition: FlowDefinition,
    override_managed: bool,
    deps: V1Deps,
) -> None:
    """The checks a hand edit of the draft passes on its transaction (save and
    the Draft history restores alike); `validate_definition_for_workspace`
    runs before the transaction opens."""
    # A code-managed flow's source of truth is the repo. A hand-edit needs an
    # explicit override (the studio confirms first); without it, refuse rather
    # than silently clobber what the next `tamtree push` would overwrite.
    if current.managed_by == "code" and not override_managed:
        raise ApiError(
            409,
            "managed_by_code",
            "This flow is managed by code — the repository is its source of truth. "
            "Edit it in code and `tamtree push`, or override to hand-edit "
            "(your change will be overwritten by the next push).",
        )
    await _check_skill_attachments(conn, definition, deps.registry)


async def _write_draft(
    conn: AsyncConnection,
    ctx: WorkspaceContext,
    deps: V1Deps,
    flow_id: str,
    definition: FlowDefinition,
    *,
    source: DraftSource,
    restored_from: str | None = None,
) -> None:
    """Replace the draft, recording the revision first (draft history)."""
    dumped = definition.model_dump(mode="json", by_alias=True)
    flow_type, task_queue = _flow_routing(definition)
    await record_draft_revision(
        conn,
        workspace_id=ctx.workspace_id,
        flow_id=flow_id,
        definition=dumped,
        source=source,
        author_id=_session_user_id(ctx),
        restored_from=restored_from,
    )
    await conn.execute(
        text(
            "UPDATE flows SET draft_definition = CAST(:definition AS jsonb),"
            " flow_type = :flow_type, task_queue = :task_queue,"
            " updated_at = now() WHERE id = :id"
        ),
        {
            "definition": json.dumps(dumped),
            "flow_type": flow_type,
            "task_queue": task_queue,
            "id": flow_id,
        },
    )
    await sync_code_packages(conn, ctx, definition, deps=deps)


def _session_user_id(ctx: WorkspaceContext) -> str | None:
    """`flow_versions.published_by` from the session principal (`user:{id}`)."""
    principal = ctx.principal
    return principal.removeprefix("user:") if principal.startswith("user:") else None


async def _fetch_published_definition(
    conn: AsyncConnection, workspace_id: str, flow_id: str
) -> FlowDefinition | None:
    row = (
        await conn.execute(
            text(
                "SELECT v.definition FROM flows f"
                " JOIN flow_versions v ON v.id = f.active_version_id"
                " WHERE f.id = :id AND f.workspace_id = :ws"
            ),
            {"id": flow_id, "ws": workspace_id},
        )
    ).first()
    return FlowDefinition.model_validate(row.definition) if row is not None else None


async def _restore_draft(
    flow_id: str,
    definition: FlowDefinition,
    body: DraftRestoreIn,
    ctx: WorkspaceContext,
    deps: V1Deps,
    *,
    restored_from: str | None,
    action: str,
    metadata: dict[str, Any],
    edit_session: str | None = None,
) -> StudioFlowOut:
    """Write `definition` into the draft as a `restore` revision — a hand edit,
    so it passes the save path's checks — and audit it. Never publishes."""
    await validate_definition_for_workspace(
        definition, deps.registry, engine=deps.db, workspace_id=ctx.workspace_id
    )
    async with _tx(deps, ctx.workspace_id) as conn:
        current = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        await check_edit_lock(conn, flow_id, edit_session, _session_user_id(ctx))
        await _guard_draft_write(conn, current, definition, body.override_managed, deps)
        # An older version or draft revision with blank members is
        # restored with them made agents (the legacy conversion).
        raw = definition.model_dump(mode="json", by_alias=True)
        if await materialize_blank_members(conn, ctx.workspace_id, raw, current.name):
            definition = FlowDefinition.model_validate(raw)
        await _write_draft(
            conn, ctx, deps, flow_id, definition, source="restore", restored_from=restored_from
        )
        await record_audit(
            conn,
            ctx,
            action=action,
            target_type="flow",
            target_id=flow_id,
            metadata=metadata,
        )
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    return _flow_out(row)


_STEP_TEST_TIMEOUT = timedelta(minutes=6)


async def _check_code_run_rate(
    request: Request, workspace_id: str, *, bucket: str = "coderun"
) -> None:
    """Noisy-neighbour: a per-workspace requests/minute cap on Run Code,
    reusing the limiter. Fails open (the limiter itself fails open on a
    Redis outage — availability over strictness). `bucket` keeps another
    author-pressed request (the sample fetch) under the same rate without
    spending Run Code's."""
    limiter = getattr(request.app.state, "rate_limiter", None)
    rpm = Settings().code_run_rate_per_min
    if limiter is None or rpm <= 0:
        return
    limits = KeyLimits(key_ref=f"{bucket}:{workspace_id}", rate_limit_rpm=rpm)
    try:
        await limiter.acquire(limits)  # no concurrency permit → nothing to release
    except RateLimited as error:
        detail = {"retry_after_s": error.retry_after_s} if error.retry_after_s is not None else None
        raise ApiError(429, error.code, error.message, detail=detail) from error


async def _run_node_outputs(
    deps: V1Deps, workspace_id: str, flow_id: str, run_id: str | None
) -> dict[str, dict[str, Any]]:
    """One run's stored step outputs, `node_id -> {port: [raw item, …]}`.

    The same documents `_load_node_items` (`activities/pipeline/base.py`) reads to
    build a real run's `$node()` scope, fetched the way every other editor read
    of a step output does it: the ref out of `run_steps` inside the transaction,
    the document out of the object store outside it.

    Workspace- and flow-scoped in the query itself, so a `run_id` belonging to
    another workspace, or to another flow (authz: the route gate checked
    only the flow), selects nothing and resolves like a run that does not
    exist. No
    new reachability either way: these are the outputs the editor's own run
    viewer already renders for this run.
    """
    if not run_id or deps.object_store is None:
        return {}
    async with _tx(deps, workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT node_id, output_ref FROM run_steps"
                    " WHERE workspace_id = :ws AND run_id = :run"
                    " AND run_id IN (SELECT id FROM runs WHERE id = :run AND flow_id = :flow)"
                    " AND output_ref IS NOT NULL"
                ),
                {"ws": workspace_id, "run": run_id, "flow": flow_id},
            )
        ).fetchall()
    docs: dict[str, dict[str, Any]] = {}
    for row in rows:
        stored = await deps.object_store.get_json(str(row.output_ref))
        if isinstance(stored, dict):
            docs[str(row.node_id)] = stored
    return docs


async def _code_run_scope(
    deps: V1Deps,
    workspace_id: str,
    flow_id: str,
    node_id: str,
    override: list[dict[str, Any]] | None,
    run_id: str | None = None,
) -> tuple[dict[str, dict[str, list[Item]]], list[dict[str, Any]], dict[str, Any]]:
    """Assemble the editor's sample scope from the draft's pinned data:
    `node_items` (id → port → items, for `{{ }}` upstream refs), the sample fed to
    the code — the caller's `sample_items`, else the node's pinned upstream
    output, else a single empty item — and the `$vars` as the flow declares
    them, which is what the first step of a real run would see.

    **Every node the flow declares, not only the pinned ones.** This used to
    iterate `pinned_data`, so a step with no pin was not in the scope at all and
    `$node("if_1", "true")` came back as `unknown node 'if_1'` — a typo's error
    for a reference the picker itself had just written and a run resolves fine.
    (The port half of that was fixed first, in `2fb7b6b0`; the node half is
    this, and until it landed the gap had only moved up a level and changed its
    wording.) Now every node in the definition is seeded with every port its
    manifest declares, which is what `_load_node_items` does for a run, so the
    editor and the run agree about what counts as a typo: a declared port that
    received nothing resolves to `[]`, a step that is not in the flow is still
    an error. A pin left behind by a deleted step is dropped rather than
    resolved, for the same reason — the run cannot see it either.

    **Three sources for a node's items, in order.** The open run's stored
    output for that step, then its pinned data, then nothing:

    * **The run** (`run_id`) is the answer whenever the editor has one loaded.
      Testing a step against anything but the run on screen is a surprise every
      time — "I ran the flow, I can see the 3 and the 2, the Code step cannot"
      was the reported failure, and it was exactly true: the endpoint took no
      run id at all. These are read per port, as the run wrote them, so a
      branch here holds what that branch actually routed.
    * **A pin** stands in for a step the run did not reach. `pinned_data` is
      stored per *node* and cannot say which branch its items came out of, so
      its items are seeded under **every** port the manifest declares. An
      approximation, and an honest one: an If *routes* items rather than
      reshaping them, so every branch carries the same fields and only the split
      between them is missing — precisely what a pin does not record.
    * **Neither** leaves the declared ports empty, which reads as "this step has
      not produced anything", not as "no such step".

    Seeding a declared port empty is worse than seeding it wrong only when the
    alternative is silence; it is better than an error that reads like a typo on
    a reference that is correct."""
    async with _tx(deps, workspace_id) as conn:
        flow = await _fetch_flow(conn, workspace_id, flow_id)
    node_items: dict[str, dict[str, list[Item]]] = {}
    upstream_sample: list[dict[str, Any]] = []
    definition: FlowDefinition | None = None
    if flow.draft_definition:
        with contextlib.suppress(Exception):
            definition = FlowDefinition.model_validate(flow.draft_definition)
    pinned = (definition.pinned_data if definition else None) or {}
    from tamtree_server.plugins.declarative import resolve_node_manifests

    manifests = await resolve_node_manifests(
        deps.registry, workspace_id=workspace_id, engine=deps.db
    )
    run_docs = await _run_node_outputs(deps, workspace_id, flow_id, run_id)
    for node in definition.nodes if definition else []:
        # The step under test has no output of its own yet, in a run or here.
        if node.id == node_id:
            continue
        manifest = manifests.get(node.type)
        # A node whose manifest is not resolvable — an uninstalled plugin, a
        # step from an extension that failed to load — falls back to `main`,
        # which is what `$node("x")` has always meant and what this built before.
        ports = [port.name for port in manifest.outputs] if manifest else []
        seeded: dict[str, list[Item]] = {port: [] for port in (ports or ["main"])}
        doc = run_docs.get(node.id)
        if doc is not None:
            # Per port, as the run wrote them: a branch holds what it routed.
            for port_name, raw_items in doc.items():
                if isinstance(raw_items, list):
                    seeded[port_name] = [Item.model_validate(raw) for raw in raw_items]
        elif pinned.get(node.id):
            seeded = {port: list(pinned[node.id]) for port in seeded}
        node_items[node.id] = seeded
    if definition is not None:
        upstream = [
            (c.from_node, c.from_port) for c in definition.connections if c.to_node == node_id
        ]
        for up, from_port in upstream:
            # Run before pin, the same order the scope above uses, so the items
            # the code is handed and the items `$node("up")` resolves to cannot
            # come from two different places. Read from the port that actually
            # feeds this step: a Code node wired to an If's `true` branch tests
            # against what went down `true`, not down `false`.
            doc = run_docs.get(up) or {}
            routed = doc.get(from_port or "main")
            if isinstance(routed, list) and routed:
                upstream_sample = [item for item in routed if isinstance(item, dict)]
                break
            if pinned.get(up):
                upstream_sample = [it.model_dump(mode="json", by_alias=True) for it in pinned[up]]
                break
    sample = override if override is not None else (upstream_sample or [{"json": {}}])
    return node_items, sample, variable_defaults(definition)
