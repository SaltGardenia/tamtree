"""Config-mutation audit sweep.

Every mutating `/api` route produces one `audit_log` row without hand-editing
each handler: an HTTP middleware derives `resource.verb` actions from the
same `(METHOD, path_format)` keys the authz matrix enumerates, so the
two stay in lockstep (one collection test asserts total coverage).

Three route classes:
- **generic** — the middleware writes `agent.create`, `folder.delete`, … on
  a 2xx, with the trailing path param as the target id;
- **handler-owned** (`HANDLER_OWNED`) — routes whose handlers already write
  richer same-transaction rows (policies, admin, publish/rollback,
  template import); the middleware skips their successes to avoid doubles;
- **run triggers** (`ACTION_OVERRIDES` → `run.trigger`) — the "audit …
  every run trigger" half for the studio surface (test-run, crew chat,
  eval-suite runs). `/v1` + webhook triggers are the follow-up slice.

Denied attempts: the authz-matrix gate stamps `request.state` before raising,
and the middleware records the 403 as `outcome='denied'` — for every route,
including handler-owned ones (their handlers never ran).

The row is written post-response in its own short transaction (RLS context
from the session workspace). A failed audit write logs a warning and never
fails the request — the mutation already committed; losing one generic row
beats turning every endpoint fail-closed on a second connection. Request
bodies are never recorded (credentials travel through these routes).
"""

import json
import logging
from collections.abc import Awaitable, Callable

from fastapi import Request, Response
from fastapi.routing import APIRoute
from sqlalchemy import text
from tamtree_kernel.hooks import WorkspaceContext

from tamtree_server.auth.authz import ROUTE_TABLE, extension_handler_audited, route_template
from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.telemetry import record_soft_failure

__all__ = [
    "ACTION_OVERRIDES",
    "HANDLER_OWNED",
    "audit_sweep_middleware",
    "derive_audit_action",
]

logger = logging.getLogger(__name__)

_MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_VERBS = {"POST": "create", "PUT": "update", "PATCH": "update", "DELETE": "delete"}

# Mutating routes whose handlers write their own richer audit rows in the
# same transaction as the mutation — the sweep skips their successes.
HANDLER_OWNED: frozenset[tuple[str, str]] = frozenset(
    {
        # The App Runtime handlers record the previous status in the same
        # transaction as the change — which tier a workspace moved off is the
        # part worth keeping, and a generic `create`/`delete` row loses it.
        ("POST", "/api/app-runtime"),
        ("PATCH", "/api/app-runtime"),
        ("DELETE", "/api/app-runtime"),
        # The handler records `agent.derive` against the *new* agent with
        # the base it came from; the sweep's row would name only the base.
        ("POST", "/api/agents/{agent_id}/derive"),
        ("DELETE", "/api/keys/{key_id}"),
        ("DELETE", "/api/policies/{policy_id}"),
        ("DELETE", "/api/workspaces/invites/{invite_id}"),
        ("DELETE", "/api/workspaces/members/{user_id}"),
        ("PATCH", "/api/policies/{policy_id}"),
        ("PATCH", "/api/workspaces"),
        ("PATCH", "/api/workspaces/members/{user_id}"),
        ("POST", "/api/workspaces/members/{user_id}/mfa/reset"),
        # Hand events: the shared conversation handler audits only the
        # messages that *start* a run (a signal into a live run is input,
        # not a trigger) — the sweep's per-2xx row would double-count.
        ("POST", "/api/conversations/{conversation_id}/message"),
        # Ask: the same shared handler audits a message that starts a run.
        ("POST", "/api/assistant/sessions/{session_id}/message"),
        # Answer delivery: the retry handler audits its own `run.trigger`,
        # with the run it replays.
        ("POST", "/api/conversations/{conversation_id}/turns/{run_id}/retry"),
        ("POST", "/api/flows/{flow_id}/publish"),
        # Phase 4 approval gate: the handler records *which* gate was answered
        # and how, in the same transaction as the signal. A generic
        # `run.create` row beside it would say less and count twice.
        ("POST", "/api/runs/{run_id}/human"),
        # The handler records `run.cancel` itself, once the workflow handle
        # accepts the request — a generic `run.update` row would say less.
        ("POST", "/api/runs/{run_id}/cancel"),
        ("POST", "/api/flows/{flow_id}/versions/{version}/rollback"),
        # The handler records `flow.version_restore` with
        # the version restored, in the same transaction as the draft write.
        ("POST", "/api/flows/{flow_id}/versions/{version}/restore"),
        # The handler records `flow.versions_delete` with the versions and
        # the run count (a preview deletes nothing and records nothing).
        ("POST", "/api/flows/{flow_id}/versions/delete"),
        # Acquiring/renewing (every ~20 s per open editor) and releasing
        # the edit lock change no configuration — a row per renewal would bury
        # the log. A take-over is recorded by its handler.
        ("POST", "/api/flows/{flow_id}/edit-lock"),
        ("DELETE", "/api/flows/{flow_id}/edit-lock"),
        # A preview reads; it changes nothing worth a row.
        ("POST", "/api/flows/{flow_id}/schedule-preview"),
        ("POST", "/api/flows/{flow_id}/edit-lock/take-over"),
        ("POST", "/api/keys"),
        ("POST", "/api/policies"),
        ("POST", "/api/templates/import"),
        # Both handlers record the template's name and version in the same
        # transaction as the row they write. The sweep's generic row carries
        # neither and would count each publish twice.
        ("POST", "/api/templates/publish"),
        ("DELETE", "/api/templates/workspace/{template_id}"),
        ("POST", "/api/workspaces/invites"),
        ("POST", "/api/workspaces/members"),
        ("PUT", "/api/guardrails/{detector}"),
        # A POST only because it carries a body; it reads
        # and starts nothing, and the editor asks it on every hover. Denied
        # attempts are still recorded.
        ("POST", "/api/flows/{flow_id}/run-plan"),
        # The palette records every open of a workflow, agent
        # or run; it changes no configuration, and a row per open would bury
        # the log. Denied attempts are still recorded.
        ("POST", "/api/search/recent"),
        # 3.1: a read the editor makes as the author types.
        ("POST", "/api/flows/{flow_id}/nodes/{node_id}/preview"),
        # The handlers record `step.ai_propose` / `step.ai_explain`.
        ("POST", "/api/flows/{flow_id}/nodes/{node_id}/propose"),
        ("POST", "/api/flows/{flow_id}/nodes/{node_id}/explain"),
        # 1.6: the handler records `step.test` itself, naming the step, the
        # mode and every step that ran live, which a generic row cannot.
        ("POST", "/api/flows/{flow_id}/nodes/{node_id}/test-step"),
        # Verified targets: the handlers record the target's value with the
        # change, and the intrusive-scans flag under its own action names.
        ("POST", "/api/targets"),
        ("PATCH", "/api/targets/{target_id}"),
        ("DELETE", "/api/targets/{target_id}"),
    }
)

# Irregular names the derivation below can't guess. Run-starting routes all
# audit as `run.trigger` so one query answers "who ran what, when"; the
# handler-owned entries here keep a *denied* attempt under the same action
# name the handler's success row uses.
ACTION_OVERRIDES: dict[tuple[str, str], tuple[str, str]] = {
    ("DELETE", "/api/app-runtime"): ("app_runtime.released", "app_runtime"),
    ("DELETE", "/api/keys/{key_id}"): ("api_key.revoke", "api_key"),
    ("DELETE", "/api/workspaces/invites/{invite_id}"): ("invite.revoke", "invite"),
    ("DELETE", "/api/workspaces/members/{user_id}"): ("member.remove", "member"),
    ("PATCH", "/api/workspaces/members/{user_id}"): ("member.role_change", "member"),
    ("POST", "/api/workspaces/members/{user_id}/mfa/reset"): ("member.mfa_reset", "member"),
    ("PATCH", "/api/app-runtime"): ("app_runtime.channel_changed", "app_runtime"),
    ("POST", "/api/app-runtime"): ("app_runtime.requested", "app_runtime"),
    ("POST", "/api/change-proposals/{proposal_id}/dismiss"): (
        "change_proposal.dismiss",
        "change_proposal",
    ),
    ("POST", "/api/conversations/{conversation_id}/message"): ("run.trigger", "conversation"),
    ("POST", "/api/assistant/sessions/{session_id}/message"): ("run.trigger", "conversation"),
    ("POST", "/api/eval-suites/{suite_id}/cases/from-run/{run_id}"): (
        "eval_suite_case.seed_from_run",
        "eval_suite_case",
    ),
    ("POST", "/api/eval-suites/{suite_id}/import"): ("eval_suite_case.import", "eval_suite"),
    ("POST", "/api/flows/{flow_id}/test-cases"): ("eval_suite_case.create", "eval_suite_case"),
    ("POST", "/api/flows/{flow_id}/test-cases/default-from-pins"): (
        "eval_suite_case.migrate_pins",
        "eval_suite_case",
    ),
    ("POST", "/api/flows/{flow_id}/test-cases/from-run/{run_id}"): (
        "eval_suite_case.seed_from_run",
        "eval_suite_case",
    ),
    ("POST", "/api/eval-suites/{suite_id}/run"): ("run.trigger", "eval_suite"),
    ("POST", "/api/flows/{flow_id}/test-run"): ("run.trigger", "flow"),
    ("POST", "/api/flows/{flow_id}/versions/{version}/rollback"): ("flow.rollback", "flow"),
    ("POST", "/api/flows/{flow_id}/versions/{version}/restore"): ("flow.version_restore", "flow"),
    ("POST", "/api/flows/{flow_id}/edit-lock/take-over"): ("flow.edit_lock_takeover", "flow"),
    ("POST", "/api/keys"): ("api_key.create", "api_key"),
    ("POST", "/api/privacy/erase/{end_user_id}"): ("privacy.erase", "end_user"),
    ("POST", "/api/runs/{run_id}/cancel"): ("run.cancel", "run"),
    ("POST", "/api/runs/{run_id}/human"): ("run.approval", "run"),
    ("POST", "/api/workspaces/invites"): ("invite.create", "invite"),
    ("POST", "/api/workspaces/members"): ("member.add", "member"),
    # A check changes a target's state; it creates nothing.
    ("POST", "/api/targets/{target_id}/verify"): ("target.verify", "target"),
    # Ordering *is* the configuration change here — position 0 is the
    # collection's default model. It is a change to the collection, not to
    # a `model_collection_member` resource with a life of its own, which is
    # what the generic derivation would name it.
    ("PUT", "/api/model-collections/{collection_id}/members"): (
        "model_collection.set_members",
        "model_collection",
    ),
}


def _singular(segment: str) -> str:
    word = segment.replace("-", "_")
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith("s"):
        return word[:-1]
    return word


def derive_audit_action(method: str, path_format: str) -> tuple[str, str]:
    """`(METHOD, path_format)` → `(action, target_type)`.

    `/api/agents/{agent_id}` PATCH → `agent.update`; a trailing static
    segment on a POST is the verb itself: `/api/flows/{flow_id}/activate` →
    `flow.activate`.
    """
    override = ACTION_OVERRIDES.get((method, path_format))
    if override is not None:
        return override
    segments = [s for s in path_format.split("/") if s and s != "api"]
    statics = [s for s in segments if not s.startswith("{")]
    # a non-plural trailing static on a POST is the verb itself (…/activate,
    # …/publish); a plural one is a sub-collection create (…/cases)
    if (
        method == "POST"
        and not segments[-1].startswith("{")
        and len(statics) > 1
        and not statics[-1].endswith("s")
    ):
        verb = statics[-1].replace("-", "_")
        resource = "_".join(_singular(s) for s in statics[:-1])
    else:
        verb = _VERBS[method]
        resource = "_".join(_singular(s) for s in statics)
    return f"{resource}.{verb}", resource


async def audit_sweep_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """The sweep, registered via `app.middleware("http")` in `create_app`.
    The DB engine resolves lazily from `app.state.v1` (None in injected
    test/kernel-smoke apps — the sweep no-ops there)."""
    response = await call_next(request)
    try:
        await _record(request, response)
    except Exception:
        logger.warning("audit sweep write failed", exc_info=True)
        record_soft_failure("audit.sweep")
    return response


async def _record(request: Request, response: Response) -> None:
    if request.method not in _MUTATING or not request.url.path.startswith("/api"):
        return
    if request.url.path.startswith("/api/auth/"):
        # The whole auth surface is hand-audited (auth.login /
        # auth.logout / auth.password_change) — its routes sit outside the
        # authz matrix, so the sweep's derivation would drift from the
        # handler-owned action names.
        return
    deps = getattr(request.app.state, "v1", None)
    if deps is None:
        return
    ctx: WorkspaceContext | None = getattr(request.state, "workspace", None)
    if ctx is None:  # anonymous (webhook ingress etc.) — hand-audited
        return
    denied = getattr(request.state, "authz_denied", False)
    if denied:
        outcome = "denied"
    elif 200 <= response.status_code < 300:
        outcome = "success"
    else:  # validation/conflict noise is not an audit event
        return
    route = request.scope.get("route")
    if not isinstance(route, APIRoute):
        return
    # An extension's route matches with its router's own template; the full
    # one carries the `/api/x/{name}` mount, as the authz gate reads it.
    template = route_template(request, route)
    key = (request.method, template)
    if outcome == "success" and (key in HANDLER_OWNED or key in extension_handler_audited()):
        return  # the handler wrote the richer row in-transaction
    # Derived from the router's own template, so an extension's row reads
    # `thing.update`, not one named after the mount.
    action, target_type = derive_audit_action(request.method, route.path_format)
    params = list(request.path_params.values())
    target_id = str(params[-1]) if params else None
    principal = ctx.principal
    actor_user_id = principal.removeprefix("user:") if principal.startswith("user:") else None
    metadata: dict[str, str] = {"method": request.method, "path": template}
    permission = getattr(request.state, "authz_permission", None)
    if denied and permission:
        metadata["permission"] = permission  # beside the role, in its own column
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        await conn.execute(
            text(
                "INSERT INTO audit_log (workspace_id, actor_user_id, actor_role, action,"
                " target_type, target_id, outcome, metadata)"
                " VALUES (:ws, :actor, :role, :action, :ttype, :tid, :outcome, :metadata)"
            ),
            {
                "ws": ctx.workspace_id,
                "actor": actor_user_id,
                "role": ctx.role,
                "action": action,
                "ttype": target_type,
                "tid": target_id,
                "outcome": outcome,
                "metadata": json.dumps(metadata),
            },
        )


def sweep_coverage() -> dict[tuple[str, str], str]:
    """Every mutating matrix route → the action it audits as (test surface)."""
    return {key: derive_audit_action(*key)[0] for key in ROUTE_TABLE if key[0] in _MUTATING}
