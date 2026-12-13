"""Access control for every `/api` and `/v1` route (§7.1, WS7; authz-framework).

**One vocabulary.** Every decision is about a permission from
`permissions.CATALOGUE`. A member's grants come from the registered
`AuthorizationPolicy` hook (core default: `RoleTablePolicy`, the four fixed
roles as permission sets); an API key's grants are its creator's narrowed to
its scopes (`key_scopes.key_grants`). `Authz` is the only code that turns
grants into a yes or no.

**One route table.** `ROUTE_TABLE` maps every `/api` route to a `Rule`: the
permission it needs, or `ANY_MEMBER`. The default role table reproduces the
P9.3 role matrix it replaced exactly (`test_authz_snapshot.py`, against the
golden record frozen at the authz-framework branch point). What each role
holds, in brief:

- **viewer** reads (content, run traces, config listings; credential
  listings are already redacted).
- **editor** builds and ships content: flows, agents, skills, personas, KBs,
  evals, proposals, test runs, publishing (the P7.5 promotion gate is the
  safety net), credentials and OAuth, crew conversations.
- **admin** configures and administers the workspace: models, routing,
  guardrails, budgets, plugins, MCP servers (SEC-F4), the eval judge, GDPR
  erase, members, API keys, audit, workspace settings.
- **owner** additionally holds the destructive and instance-wide ones:
  `grant:admin`, `delete:workspace`, `declare:plugins`.

Enforcement is one function, `enforce`, used by the studio gate
(`enforce_studio_authz`, attached to every studio router at `create_app`
assembly) and by the `/v1` `scope()` declaration. **Default deny:** an `/api`
route with no table entry is refused outright, and the matrix test keeps the
table and the mounted `/api` surface in exact bijection, so adding a route
without classifying it fails CI, not review.

Finer rules live in handlers, as `authz.can(...)` / `authz.require(...)`
(the P7.2 mandatory-policy gate, the owner-only member grants, …). Where a
rule is per-target the route row carries the coarser permission.
"""

import logging
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Annotated, Literal

from fastapi import Depends, Request
from fastapi.routing import APIRoute
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel import PluginRegistry
from tamtree_kernel.application import ExtensionAuthorization
from tamtree_kernel.hooks import AuthorizationPolicy, Grants, WorkspaceContext

from tamtree_server.auth import ApiKeyAuth, require_workspace
from tamtree_server.db.tenant import set_tenant
from tamtree_server.deps import base_deps
from tamtree_server.permissions import (
    ANY_MEMBER,
    CATALOGUE,
    ROLE_PERMISSIONS,
    CatalogueFrozenError,
    Permission,
    _unfrozen,
    _withdraw_permissions,
    is_frozen,
    register_permissions,
)
from tamtree_server.v1 import ApiError

__all__ = [
    "PATH_PARAMS",
    "RESOURCE_TYPES",
    "ROUTE_TABLE",
    "STUDIO_AUTHZ_EXEMPT",
    "Authz",
    "AuthzDep",
    "ListScope",
    "ResourceRef",
    "ResourceType",
    "RoleTablePolicy",
    "Rule",
    "current_authz",
    "enforce",
    "enforce_studio_authz",
    "install_extension_authorization",
    "is_extended",
    "key_is_wildcard",
    "policy_of",
    "register_routes",
    "resolve_grants",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Rule:
    """What one route needs."""

    #: A `CATALOGUE` name, or `ANY_MEMBER`.
    permission: str
    #: The route returns or changes workspace-wide data: a principal holding
    #: the permission on some projects only is refused (phase 2, A6).
    wide: bool = False
    #: For a route with no resource in its path, what a principal holding the
    #: permission on some projects only gets (A6). `deny` (the default): refused.
    #: `shared`: allowed, the route reads or uses shared resources only (AD2).
    #: `handler`: allowed, the handler limits it to the caller's projects (a
    #: listing filter or a body-target check). A route with a project-bearing
    #: path parameter is checked on that target whatever this says.
    partial: "Partial" = "deny"


Partial = Literal["deny", "shared", "handler"]

_ANY = Rule(ANY_MEMBER)

# Routes deliberately outside the matrix — each has its own auth story:
# health is public and the auth surface manages the session itself (`/me`
# needs a session but no minimum role).
STUDIO_AUTHZ_EXEMPT: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/health"),
        ("POST", "/api/auth/register"),
        ("POST", "/api/auth/login"),
        ("POST", "/api/auth/logout"),
        ("GET", "/api/auth/me"),
        # Password change needs a session but no minimum role (any member may
        # rotate their own credential); it hand-audits per SEC-H1 (P9.5).
        ("POST", "/api/auth/password"),
        # Workspace list/switch: user-scoped auth surface — membership, not
        # current-workspace role, is the gate (a viewer must still list and
        # switch), so the role matrix is irrelevant. Both require a session and
        # enforce membership in-handler (WM3/WM8).
        ("GET", "/api/auth/workspaces"),
        ("POST", "/api/auth/workspaces/switch"),
        # Signed-in invite preview/accept: the invite (bound to the session
        # user's email), not any current-workspace role, is the gate — a viewer
        # can accept an invite to another workspace. Session required; the
        # uniform 410 hides whether an invite exists (WM7).
        ("POST", "/api/auth/invites/preview"),
        ("POST", "/api/auth/invites/accept"),
        # The caller's own account (user-profile): each acts only on the
        # session user's `users` row, so any member may use them. The avatar
        # read checks current-workspace membership in-handler.
        ("PATCH", "/api/auth/me"),
        ("PUT", "/api/auth/me/avatar"),
        ("DELETE", "/api/auth/me/avatar"),
        ("POST", "/api/auth/sessions/revoke-others"),
        ("POST", "/api/auth/email/change"),
        ("POST", "/api/auth/email/confirm"),
        # The caller's own second factor: status, enrol, turn off. Each acts
        # only on the session user's account.
        ("GET", "/api/auth/mfa"),
        ("POST", "/api/auth/mfa/totp/start"),
        ("POST", "/api/auth/mfa/totp/confirm"),
        ("POST", "/api/auth/mfa/disable"),
        # The second sign-in step: no session yet, only the pending cookie a
        # correct password set, like login itself.
        ("POST", "/api/auth/mfa/verify"),
        # Sign-in through identity providers: the list and the start are for
        # the signed-out login page, and the callback is where the provider
        # sends the browser back (its state cookie is the gate). Linking needs
        # a session and acts only on the caller's own account.
        ("GET", "/api/auth/providers"),
        ("POST", "/api/auth/providers/{provider_id}/login"),
        ("POST", "/api/auth/providers/{provider_id}/link"),
        ("GET", "/api/auth/callback/{provider_id}"),
        # The caller's own linked identities.
        ("GET", "/api/auth/identities"),
        ("DELETE", "/api/auth/identities/{identity_id}"),
        ("GET", "/api/users/{user_id}/avatar"),
        # Which edition is running and which features are on: the editor asks
        # before it knows anything else, so any signed-in member may read it.
        ("GET", "/api/edition"),
    }
)

# (METHOD, path_format) -> Rule. Keep entries grouped by resource and
# alphabetical within the group, mirroring the route inventory. The comments
# are the review trail of why each route sits where it does; the minimum
# roles they mention are the fixed roles that hold each permission.
ROUTE_TABLE: dict[tuple[str, str], Rule] = {
    # -- instance administration: the declared plugin set (H11, D-H8) ---------
    # The one surface whose subject is the *deployment* rather than the
    # workspace, which is why the write is the matrix's first `owner` row: an
    # admin configures this workspace, and declaring which code the whole
    # instance runs is a step past that. Not an in-handler rule like the
    # member-grant ones — nothing about it is per-target, so it belongs here
    # where it is reviewable. Reads stay admin (a rollout's state is operator
    # information, and seeing it is how an admin knows to ask an owner).
    # The router additionally refuses the hosted multi-tenant profile outright:
    # a tenant does not declare a shared image's contents (SEC-G1 corollary).
    ("GET", "/api/admin/plugin-set"): Rule("write:settings"),
    ("POST", "/api/admin/plugin-set"): Rule("declare:plugins"),
    ("GET", "/api/admin/plugin-set/rollout"): Rule("write:settings"),
    # -- agents (P-AGENTS) ----------------------------------------------------
    ("GET", "/api/agents"): Rule("read:workspace"),
    ("POST", "/api/agents"): Rule("write:agents"),
    # one batched query set for the whole listing (task 6.5) — same footing
    # as the per-agent insights read below
    ("GET", "/api/agents/rollup"): Rule("read:usage"),
    ("GET", "/api/agents/builtin-tools"): Rule("read:workspace"),
    ("DELETE", "/api/agents/{agent_id}"): Rule("write:agents"),
    ("GET", "/api/agents/{agent_id}"): Rule("read:workspace"),
    ("PATCH", "/api/agents/{agent_id}"): Rule("write:agents"),
    # LA5 Save as new agent: creates an agent, so the create's footing
    ("POST", "/api/agents/{agent_id}/derive"): Rule("write:agents"),
    # read-only spend/activity rollup, same footing as /api/insights/summary
    # and /api/usage/summary (task 5.4; absorbs D-AI9's separate usage endpoint)
    ("GET", "/api/agents/{agent_id}/insights"): Rule("read:usage"),
    # version history + restore-source read (task 3.1) — read-only, same
    # footing as insights; the actual restore write goes through the
    # existing PATCH above (IA3, one write path)
    ("GET", "/api/agents/{agent_id}/versions"): Rule("read:workspace"),
    ("GET", "/api/agents/{agent_id}/versions/{version}"): Rule("read:workspace"),
    # active-graph usage scan for the header subtitle/delete-confirm copy
    # (task 3.2)
    ("GET", "/api/agents/{agent_id}/usage"): Rule("read:workspace"),
    # -- embeddable widgets (P8.4, WS6) — content CRUD, so editor --
    ("GET", "/api/widgets"): Rule("read:workspace"),
    ("POST", "/api/widgets"): Rule("write:flows"),
    ("GET", "/api/widgets/{widget_id}"): Rule("read:workspace"),
    ("PATCH", "/api/widgets/{widget_id}"): Rule("write:flows"),
    ("DELETE", "/api/widgets/{widget_id}"): Rule("write:flows"),
    # -- budgets + usage (P4.9) — spend is readable, limits are admin config --
    ("DELETE", "/api/budgets"): Rule("write:settings"),
    ("GET", "/api/budgets"): Rule("read:usage"),
    ("PUT", "/api/budgets"): Rule("write:settings"),
    ("GET", "/api/usage/summary"): Rule("read:usage"),
    # -- change proposals (P7.7) ----------------------------------------------
    ("GET", "/api/change-proposals"): Rule("read:workspace"),
    ("POST", "/api/change-proposals"): Rule("draft:flows"),
    ("GET", "/api/change-proposals/{proposal_id}"): Rule("read:workspace"),
    ("POST", "/api/change-proposals/{proposal_id}/apply"): Rule("draft:flows"),
    ("POST", "/api/change-proposals/{proposal_id}/dismiss"): Rule("draft:flows"),
    # -- studio conversations (P4.6 crew chat) --------------------------------
    ("POST", "/api/conversations"): Rule("run:flow"),
    ("POST", "/api/conversations/{conversation_id}/message"): Rule("run:flow"),
    # Answer delivery R1: retrying a failed turn is a new turn, like a message.
    ("POST", "/api/conversations/{conversation_id}/turns/{run_id}/retry"): Rule("run:flow"),
    # Chat run grouping A7: reading a chat is reading its runs.
    ("GET", "/api/conversations/{conversation_id}"): Rule("read:runs"),
    # -- workflow composer (§20.3) --------------------------------------------
    # `editor`, including the stream: a composer turn is part of an editing
    # session — it delivers a definition the client applies to the draft — so
    # tailing one is not the read-only act that `viewer` covers.
    ("POST", "/api/flows/{flow_id}/composer/message"): Rule("draft:flows"),
    ("POST", "/api/flows/{flow_id}/composer/agents"): Rule("draft:flows"),
    ("GET", "/api/flows/{flow_id}/composer/turns/{turn_id}/stream"): Rule("draft:flows"),
    # -- credentials (P5.2/P5.3) — listings are redacted (SEC-B3) -------------
    ("GET", "/api/credentials"): Rule("read:workspace"),
    ("POST", "/api/credentials"): Rule("write:credentials"),
    ("GET", "/api/credentials/types"): Rule("read:workspace"),
    ("DELETE", "/api/credentials/{credential_id}"): Rule("write:credentials"),
    ("PUT", "/api/credentials/{credential_id}"): Rule("write:credentials"),
    # §7 credential setup: a step's guidance is computed from the stored
    # (non-secret) fields, and the merge-write is a credential write.
    ("PATCH", "/api/credentials/{credential_id}/data"): Rule("write:credentials"),
    ("GET", "/api/credentials/{credential_id}/setup/{step_id}"): Rule("write:credentials"),
    # Decrypts to say which fields are stored; never returns a secret.
    ("GET", "/api/credentials/{credential_id}/fields"): Rule("write:credentials"),
    ("GET", "/api/credentials/{credential_id}/authorize"): Rule("write:credentials"),
    ("POST", "/api/credentials/{credential_id}/test"): Rule("write:credentials"),
    # The OAuth callback is a browser redirect riding the same session cookie
    # (the handler additionally validates the signed CSRF `state`, P5.3).
    ("GET", "/api/oauth/callback"): Rule("write:credentials"),
    # Legacy per-credential alias, kept for flows started before the stable URL.
    ("GET", "/api/oauth/callback/{credential_id}"): Rule("write:credentials"),
    # -- end users (P6.4) -----------------------------------------------------
    ("GET", "/api/end-users"): Rule("read:end-users"),
    ("POST", "/api/end-users"): Rule("manage:end-users"),
    ("GET", "/api/end-users/{end_user_id}"): Rule("read:end-users"),
    ("POST", "/api/end-users/{end_user_id}/merge"): Rule("manage:end-users"),
    # -- eval suites (P7.3-P7.6) — judge/online config is workspace config ----
    ("GET", "/api/eval-suites"): Rule("read:workspace"),
    # Step Workbench 2.5: a flow's own tests. Anyone who can edit the flow can
    # edit its test cases (O2).
    ("GET", "/api/flows/{flow_id}/eval-suites"): Rule("read:workspace"),
    ("POST", "/api/flows/{flow_id}/test-cases"): Rule("draft:flows"),
    # 6.2: draft pins become the flow's Default case (D12).
    ("POST", "/api/flows/{flow_id}/test-cases/default-from-pins"): Rule("draft:flows"),
    ("POST", "/api/flows/{flow_id}/test-cases/from-run/{run_id}"): Rule("draft:flows"),
    ("POST", "/api/eval-suites"): Rule("write:evals"),
    ("GET", "/api/eval-suites/judge-profile"): Rule("read:workspace"),
    ("PUT", "/api/eval-suites/judge-profile"): Rule("write:settings"),
    ("GET", "/api/eval-suites/online-config"): Rule("read:workspace"),
    ("PUT", "/api/eval-suites/online-config"): Rule("write:settings"),
    ("DELETE", "/api/eval-suites/{suite_id}"): Rule("write:evals"),
    ("GET", "/api/eval-suites/{suite_id}"): Rule("read:workspace"),
    ("PATCH", "/api/eval-suites/{suite_id}"): Rule("write:evals"),
    ("GET", "/api/eval-suites/{suite_id}/cases"): Rule("read:workspace"),
    ("POST", "/api/eval-suites/{suite_id}/cases"): Rule("write:evals"),
    ("POST", "/api/eval-suites/{suite_id}/cases/from-run/{run_id}"): Rule("write:evals"),
    # flow-test-management E3-E5: cases as a YAML file, out and back in.
    ("GET", "/api/flows/{flow_id}/test-cases/template"): Rule("read:workspace"),
    ("GET", "/api/eval-suites/{suite_id}/export"): Rule("read:workspace"),
    ("POST", "/api/eval-suites/{suite_id}/import"): Rule("write:evals"),
    ("DELETE", "/api/eval-suites/{suite_id}/cases/{case_id}"): Rule("write:evals"),
    ("PATCH", "/api/eval-suites/{suite_id}/cases/{case_id}"): Rule("write:evals"),
    ("POST", "/api/eval-suites/{suite_id}/run"): Rule("run:flow"),
    ("GET", "/api/eval-suites/{suite_id}/runs"): Rule("read:runs"),
    ("GET", "/api/eval-suites/{suite_id}/runs/{eval_run_id}"): Rule("read:runs"),
    # -- feedback (P7.6) ------------------------------------------------------
    ("GET", "/api/feedback"): Rule("read:runs"),
    # conversation-debugging L3: a builder's thumb and note on a turn.
    ("POST", "/api/runs/{run_id}/feedback"): Rule("run:flow"),
    ("GET", "/api/runs/{run_id}/feedback"): Rule("read:runs"),
    # conversation-debugging L1: try a crew turn on the draft.
    ("POST", "/api/runs/{run_id}/try-on-draft"): Rule("run:flow"),
    ("GET", "/api/runs/{run_id}/tries"): Rule("read:runs"),
    # -- flow organization: projects/folders/tags (P9.3, §8 core = no ACLs) ----
    ("GET", "/api/folders"): Rule("read:workspace"),
    ("POST", "/api/folders"): Rule("write:flows"),
    ("DELETE", "/api/folders/{folder_id}"): Rule("write:flows"),
    ("PATCH", "/api/folders/{folder_id}"): Rule("write:flows"),
    ("GET", "/api/projects"): Rule("read:workspace"),
    # authz A6: answers about the caller's own grants only.
    ("POST", "/api/authz/check"): _ANY,
    ("GET", "/api/authz/roles"): _ANY,
    ("POST", "/api/projects"): Rule("organize:workspace"),
    ("DELETE", "/api/projects/{project_id}"): Rule("organize:workspace"),
    ("PATCH", "/api/projects/{project_id}"): Rule("organize:workspace"),
    ("GET", "/api/tags"): Rule("read:workspace"),
    ("POST", "/api/tags"): Rule("organize:workspace"),
    ("DELETE", "/api/tags/{tag_id}"): Rule("organize:workspace"),
    # -- flows (P2.6/P7.5/P9.1) -----------------------------------------------
    ("GET", "/api/flows"): Rule("read:workspace"),
    ("POST", "/api/flows"): Rule("draft:flows"),
    # one batched query set for the whole listing, same footing as agents/rollup
    ("GET", "/api/flows/rollup"): Rule("read:workspace"),
    ("DELETE", "/api/flows/{flow_id}"): Rule("write:flows"),
    ("GET", "/api/flows/{flow_id}"): Rule("read:workspace"),
    ("POST", "/api/flows/{flow_id}/duplicate"): Rule("draft:flows"),
    ("PUT", "/api/flows/{flow_id}"): Rule("draft:flows"),
    ("POST", "/api/flows/{flow_id}/activate"): Rule("write:flows"),
    ("POST", "/api/flows/{flow_id}/deactivate"): Rule("write:flows"),
    ("GET", "/api/flows/{flow_id}/gates"): Rule("read:workspace"),
    ("DELETE", "/api/flows/{flow_id}/gates/{suite_id}"): Rule("write:flows"),
    ("PUT", "/api/flows/{flow_id}/gates/{suite_id}"): Rule("write:flows"),
    ("POST", "/api/flows/{flow_id}/publish"): Rule("write:flows"),
    ("GET", "/api/flows/{flow_id}/publish-status"): Rule("read:workspace"),
    # trigger health carries a payload sample, which a viewer can already read
    # off any run's node output — read-only browsing, so the GET default holds
    # (P12.2 TR10e; the plan pencilled in editor)
    ("GET", "/api/flows/{flow_id}/triggers"): Rule("read:workspace"),
    # workspace-wide "needs attention" (triggers in error) — same sanitized
    # trigger_state health as the per-flow route, so the same viewer default
    ("GET", "/api/triggers/attention"): Rule("read:runs"),
    # Digest (A11): the waiting keys of a digest trigger, and *Release now*.
    ("GET", "/api/triggers/{trigger_id}/digest"): Rule("read:runs"),
    ("POST", "/api/triggers/{trigger_id}/digest/release"): Rule("run:flow"),
    # The Add to Digest picker: the workspace's active digests.
    ("GET", "/api/digests"): Rule("read:workspace"),
    ("POST", "/api/flows/{flow_id}/test-run"): Rule("run:flow"),
    # Step Workbench 1.2: what a test-run would do, without starting it. The
    # preflight of an editor action, so it sits on the action's rung.
    ("POST", "/api/flows/{flow_id}/run-plan"): Rule("run:flow"),
    # Phase 9: model calls about one step, the same rung as code generation.
    ("POST", "/api/flows/{flow_id}/nodes/{node_id}/propose"): Rule("draft:flows"),
    ("POST", "/api/flows/{flow_id}/nodes/{node_id}/explain"): Rule("draft:flows"),
    # 3.1 live preview: the same visibility as the step contract's samples.
    ("POST", "/api/flows/{flow_id}/nodes/{node_id}/preview"): Rule("read:workspace"),
    # 1.6 Test step: executes the step (and may send, when confirmed), the
    # same rung as Run Code and a test-run.
    ("POST", "/api/flows/{flow_id}/nodes/{node_id}/test-step"): Rule("run:flow"),
    # CN3 in-editor Run Code: executes tenant code, an editor action (TI-5).
    ("POST", "/api/flows/{flow_id}/nodes/{node_id}/test-code"): Rule("run:flow"),
    # CN6 package status: what a step declared and whether it resolved. Read-only
    # and names no secrets, so it follows the viewer default like other status.
    ("GET", "/api/flows/{flow_id}/packages"): Rule("read:workspace"),
    # T3.3 resolved output contract: the shape a step emits, with sample values
    # off its last run. Exactly step-output visibility — the samples *are* step
    # output — so it sits on the same rung as the output drawer's read.
    ("GET", "/api/flows/{flow_id}/steps/{node_id}/contract"): Rule("read:workspace"),
    # T3.7 "listen for a test event". Arming mints a public URL that will
    # accept somebody's real payload, and stopping deletes it — both are edits
    # to what the workspace is exposing, so both are editor. Reading the caught
    # delivery is editor too, unusually for a GET: the payload is arbitrary
    # inbound data that has had no chance to be reviewed, and a viewer can see
    # step *output* without being handed whatever a stranger posted at a URL.
    ("POST", "/api/flows/{flow_id}/steps/{node_id}/webhook-capture"): Rule("draft:flows"),
    ("GET", "/api/flows/{flow_id}/steps/{node_id}/webhook-capture"): Rule("draft:flows"),
    ("DELETE", "/api/flows/{flow_id}/steps/{node_id}/webhook-capture"): Rule("draft:flows"),
    # Version clarity D1b: "Fetch sample now" makes a real request with the
    # trigger's credentials, so it is an editor's, like arming a capture.
    ("POST", "/api/flows/{flow_id}/steps/{node_id}/poll-sample"): Rule("draft:flows"),
    # CN7 AI codegen: spends the workspace's model budget and produces code for
    # a step the caller must be able to edit anyway.
    ("POST", "/api/flows/{flow_id}/nodes/{node_id}/generate-code"): Rule("draft:flows"),
    # T3.10 AI schema inference: editor for the same two reasons as codegen —
    # it spends the workspace's model budget, and its result is written into a
    # param only someone who can edit the step could apply.
    ("POST", "/api/flows/{flow_id}/nodes/{node_id}/infer-output-schema"): Rule("draft:flows"),
    # D-CN8 workspace egress policy: a security control. Admin-only in both
    # directions — reading it exposes the posture, widening it is a governance act.
    ("GET", "/api/code-egress-policy"): Rule("write:settings"),
    ("PUT", "/api/code-egress-policy"): Rule("write:settings"),
    ("DELETE", "/api/code-egress-policy"): Rule("write:settings"),
    # -- workspace mail server (user-profile): holds an SMTP password ----------
    ("GET", "/api/settings/email"): Rule("write:settings"),
    ("PUT", "/api/settings/email"): Rule("write:settings"),
    ("DELETE", "/api/settings/email"): Rule("write:settings"),
    ("POST", "/api/settings/email/test"): Rule("write:settings"),
    # D16 App Runtime: reading the tier is operational transparency — an editor
    # whose Code step just failed should be able to see that the runtime is
    # `provisioning` without filing a ticket. Asking for one spends money and
    # moves the workspace onto a different execution substrate, so it sits with
    # the other governance acts.
    ("GET", "/api/app-runtime"): Rule("read:workspace"),
    # §17.13 Cloud Functions and AWS role setup: each decrypts a stored
    # credential and acts in the customer's cloud (list their functions, name
    # their External ID), so they sit with the credential routes at `editor`,
    # not with the read-only GETs.
    ("GET", "/api/functions/list"): Rule("draft:flows"),
    # C3: calls the customer's function with a stored credential, like the list.
    ("POST", "/api/functions/describe"): Rule("draft:flows"),
    # sheet-records: reads a list with a stored connection, like the lookups above.
    ("POST", "/api/records/inspect"): Rule("draft:flows"),
    ("GET", "/api/functions/aws/setup"): Rule("draft:flows"),
    ("GET", "/api/credentials/{credential_id}/aws-setup"): Rule("write:credentials"),
    ("POST", "/api/app-runtime"): Rule("write:settings"),
    ("PATCH", "/api/app-runtime"): Rule("write:settings"),
    ("DELETE", "/api/app-runtime"): Rule("write:settings"),
    # D16 batch 6 Apps. Publishing is an editor act: a version is a change to
    # code the workspace already decided to run, and the person iterating on it
    # is the developer — routing every publish through an admin would put the
    # approval on someone who is not reading the diff. Creating an App *is* the
    # decision to run a new deployable unit, and it is where a git binding (a
    # repository this workspace will execute from) is set, so it is a
    # governance act.
    ("GET", "/api/apps"): Rule("read:apps"),
    ("POST", "/api/apps"): Rule("write:settings"),
    ("GET", "/api/apps/{app_id}/versions"): Rule("read:apps"),
    ("POST", "/api/apps/{app_id}/versions"): Rule("publish:app"),
    # Same door, same decision: a sync publishes a version, it just reads the
    # bytes from the App's own repository instead of the request body.
    ("POST", "/api/apps/{app_id}/sync"): Rule("publish:app"),
    ("PUT", "/api/flows/{flow_id}/organization"): Rule("write:flows"),
    # export walks prompts/skills across the closure — an editor concern, not
    # read-only browsing (P9.4)
    ("GET", "/api/flows/{flow_id}/export"): Rule("draft:flows"),
    # B2: read-only, but editor-gated like the export it previews — a viewer
    # cannot publish, so previewing a publish tells them nothing they can act on.
    ("GET", "/api/flows/{flow_id}/publish-preview"): Rule("write:flows"),
    ("GET", "/api/flows/{flow_id}/versions"): Rule("read:workspace"),
    ("GET", "/api/flows/{flow_id}/versions/{version}"): Rule("read:workspace"),
    ("GET", "/api/flows/{flow_id}/agent-drift"): Rule("read:workspace"),
    ("POST", "/api/flows/{flow_id}/versions/{version}/rollback"): Rule("write:flows"),
    # Version clarity B1: restore a version into the draft (no publish) — a
    # draft edit, so the same footing as the draft-history restores.
    ("POST", "/api/flows/{flow_id}/versions/{version}/restore"): Rule("draft:flows"),
    # Version clarity D3a: delete versions with their runs — on the footing of
    # deleting the whole flow, which takes every version and run with it.
    ("POST", "/api/flows/{flow_id}/versions/delete"): Rule("write:flows"),
    # Version clarity C2a: the edit lock. Only someone who may edit holds one;
    # a viewer reads the holder off `GET /flows/{id}`.
    # Version clarity D1a: a read in a POST's clothing (it carries the cron on
    # screen) — viewers see when a schedule runs too.
    ("POST", "/api/flows/{flow_id}/schedule-preview"): Rule("read:workspace"),
    ("POST", "/api/flows/{flow_id}/edit-lock"): Rule("draft:flows"),
    ("DELETE", "/api/flows/{flow_id}/edit-lock"): Rule("draft:flows"),
    ("POST", "/api/flows/{flow_id}/edit-lock/take-over"): Rule("draft:flows"),
    # Draft history: everyone who can see the flow sees its revisions (settled
    # 2026-10-23); a restore is a draft edit.
    ("GET", "/api/flows/{flow_id}/drafts"): Rule("read:workspace"),
    ("GET", "/api/flows/{flow_id}/drafts/{revision_id}"): Rule("read:workspace"),
    ("POST", "/api/flows/{flow_id}/drafts/{revision_id}/restore"): Rule("draft:flows"),
    ("POST", "/api/flows/{flow_id}/drafts/{revision_id}/restore-step"): Rule("draft:flows"),
    # -- guardrails (P7.1) — runtime safety config is admin -------------------
    ("GET", "/api/guardrails"): Rule("read:workspace"),
    ("GET", "/api/guardrails/judge-profile"): Rule("read:workspace"),
    ("PUT", "/api/guardrails/judge-profile"): Rule("write:guardrails"),
    # Reading what the guardrails did is transparency, not configuration —
    # viewer, like every other read-only surface.
    ("GET", "/api/guardrails/stats"): Rule("read:workspace"),
    ("GET", "/api/guardrail-events"): Rule("read:runs"),
    # OB2-T10: seeding a case from a catch creates workspace content (an eval
    # case), which is editor work — the same footing as the policy-preview
    # judge call and `POST /api/guardrails/summary`.
    ("POST", "/api/guardrail-events/{event_id}/eval-case"): Rule("write:evals"),
    # OB2-T9: seeing which checks are firing more than they used to is the
    # same transparency; changing when that alert fires is safety config, so
    # it sits with the judge profile above.
    ("GET", "/api/guardrails/drift-alerts"): Rule("read:workspace"),
    ("GET", "/api/guardrails/drift-config"): Rule("read:workspace"),
    ("PUT", "/api/guardrails/drift-config"): Rule("write:guardrails"),
    # D1: reading the cached summary is transparency (viewer); writing one
    # costs a model call and an audit row but changes no safety config, same
    # footing as the policy-preview judge call below (editor).
    ("GET", "/api/guardrails/summary"): Rule("read:workspace"),
    ("POST", "/api/guardrails/summary"): Rule("write:policies"),
    ("DELETE", "/api/guardrails/{detector}"): Rule("write:guardrails"),
    ("PUT", "/api/guardrails/{detector}"): Rule("write:guardrails"),
    # -- insights (P9.5) — read-only spend/quality/activity rollup -----------
    ("GET", "/api/insights/summary"): Rule("read:usage"),
    # Step Workbench 3.2: the editor baselines, same rung as the dashboard.
    ("GET", "/api/insights/editor"): Rule("read:usage"),
    # -- API keys (P9.3, SEC-A5) — key material is workspace administration ---
    ("GET", "/api/keys"): Rule("manage:keys"),
    ("POST", "/api/keys"): Rule("manage:keys"),
    ("DELETE", "/api/keys/{key_id}"): Rule("manage:keys"),
    # -- knowledge bases (P6.1/P6.7) -------------------------------------------
    ("GET", "/api/knowledge-bases"): Rule("read:workspace"),
    ("POST", "/api/knowledge-bases"): Rule("write:knowledge"),
    ("DELETE", "/api/knowledge-bases/{kb_id}"): Rule("write:knowledge"),
    # Knowledge indexing 1.4: whether the indexing worker is polling. Viewer:
    # it says why a document is still queued, which anyone who can see the
    # document may ask, and it names no workspace data.
    ("GET", "/api/knowledge-bases/indexing-health"): Rule("read:workspace"),
    # Knowledge indexing 1.6: what an upload may be. Public vocabulary.
    ("GET", "/api/knowledge-bases/document-types"): Rule("read:workspace"),
    ("GET", "/api/knowledge-bases/{kb_id}"): Rule("read:workspace"),
    ("PATCH", "/api/knowledge-bases/{kb_id}"): Rule("write:knowledge"),
    ("POST", "/api/knowledge-bases/{kb_id}/publish"): Rule("write:knowledge"),
    ("GET", "/api/knowledge-bases/{kb_id}/documents"): Rule("read:workspace"),
    # Knowledge indexing 4.3: one document, and what was indexed from it. Viewer,
    # like searching it: the passages are what a search would show.
    ("GET", "/api/knowledge-bases/{kb_id}/documents/{document_id}"): Rule("read:workspace"),
    ("GET", "/api/knowledge-bases/{kb_id}/documents/{document_id}/chunks"): Rule("read:workspace"),
    # P4.2: what the KB can be filtered on. Viewer, matching search — describing
    # the shape of what is stored is not more sensitive than searching it.
    ("GET", "/api/knowledge-bases/{kb_id}/metadata-keys"): Rule("read:workspace"),
    # ADR D3: browsing an attached base's points (read-only).
    ("GET", "/api/knowledge-bases/{kb_id}/attached/points"): Rule("read:workspace"),
    # P9.3: which pipelines fed this KB and what they wrote. Viewer for the same
    # reason the documents list is — it describes what is already in the base,
    # and it is the answer to "why is this document here", which the people
    # asking are as often readers as editors.
    ("GET", "/api/knowledge-bases/{kb_id}/indexing-runs"): Rule("read:workspace"),
    ("POST", "/api/knowledge-bases/{kb_id}/documents"): Rule("write:knowledge"),
    ("DELETE", "/api/knowledge-bases/{kb_id}/documents/{document_id}"): Rule("write:knowledge"),
    ("PATCH", "/api/knowledge-bases/{kb_id}/documents/{document_id}"): Rule("write:knowledge"),
    # P4.1: only reads, but it is the add-document flow's first step and it makes
    # the server fetch a caller-supplied URL — editor, for both reasons.
    ("POST", "/api/knowledge-bases/{kb_id}/documents/preview"): Rule("write:knowledge"),
    # Knowledge indexing 4.4: how a document would be split, editor-only like
    # the add-document preview (it reads a kept original, or a sample sent).
    ("POST", "/api/knowledge-bases/{kb_id}/split-preview"): Rule("write:knowledge"),
    # Knowledge indexing 4.6: an answer preview spends model tokens, so it is
    # an editor's, unlike the search it runs first.
    ("POST", "/api/knowledge-bases/{kb_id}/answer"): Rule("write:knowledge"),
    # Knowledge indexing 5.5: what uses a knowledge base, for anyone who can see it.
    ("GET", "/api/knowledge-bases/{kb_id}/usage"): Rule("read:workspace"),
    # Knowledge indexing 4.7: saved test questions are configuration an editor
    # writes; reading them is anyone's, running them spends embeddings.
    ("GET", "/api/knowledge-bases/{kb_id}/test-questions"): Rule("read:workspace"),
    ("POST", "/api/knowledge-bases/{kb_id}/test-questions"): Rule("write:knowledge"),
    ("DELETE", "/api/knowledge-bases/{kb_id}/test-questions/{question_id}"): Rule(
        "write:knowledge"
    ),
    ("POST", "/api/knowledge-bases/{kb_id}/test-questions/run"): Rule("write:knowledge"),
    ("POST", "/api/knowledge-bases/{kb_id}/documents/{document_id}/reingest"): Rule(
        "write:knowledge"
    ),
    # Knowledge indexing 4.2: stopping an ingest is an edit of the base, like
    # starting one.
    ("POST", "/api/knowledge-bases/{kb_id}/documents/{document_id}/cancel"): Rule(
        "write:knowledge"
    ),
    ("POST", "/api/knowledge-bases/{kb_id}/reindex"): Rule("write:knowledge"),
    # Knowledge indexing 2.3: rebuilds, an editor's action like reindex. The
    # pre-flight is a read that prices one.
    ("GET", "/api/knowledge-bases/{kb_id}/rebuild/preflight"): Rule("write:knowledge"),
    ("POST", "/api/knowledge-bases/{kb_id}/rebuild"): Rule("write:knowledge"),
    ("POST", "/api/knowledge-bases/{kb_id}/rebuild/cancel"): Rule("write:knowledge"),
    ("POST", "/api/knowledge-bases/{kb_id}/rebuild/swap"): Rule("write:knowledge"),
    # P6.4 "Sync now": editor, like reindex. It starts ingests and can spend
    # on embeddings, so it is a write however cheap an unchanged run turns out.
    ("POST", "/api/knowledge-bases/{kb_id}/sync"): Rule("write:knowledge"),
    # P8.1 (D-K12) bring-your-own vector stores. Listing is viewer — a connection
    # holds no secret (the credential is a reference into the §7 store), and
    # anyone who may see which knowledge bases exist may see where they are
    # stored. Writing is editor: it points a KB's vectors at an endpoint.
    ("GET", "/api/vector-store-connections"): Rule("read:workspace"),
    ("POST", "/api/vector-store-connections"): Rule("write:knowledge"),
    ("PATCH", "/api/vector-store-connections/{connection_id}"): Rule("write:knowledge"),
    ("DELETE", "/api/vector-store-connections/{connection_id}"): Rule("write:knowledge"),
    # B5: a probe reads nothing private and changes nothing, so viewers may ask.
    ("POST", "/api/vector-store-connections/{connection_id}/health"): Rule("read:workspace"),
    # 4.8: embeds one short text and probes the store, so an editor's action.
    ("POST", "/api/vector-store-connections/{connection_id}/fit"): Rule("write:knowledge"),
    # ADR D3: what a store holds is shown to the people who may attach it.
    ("GET", "/api/vector-store-connections/{connection_id}/collections"): Rule("write:knowledge"),
    ("GET", "/api/vector-store-connections/{connection_id}/collections/{collection}"): Rule(
        "write:knowledge"
    ),
    # Knowledge indexing 3.4/2.4: drops the store refused, and forgetting one
    # (someone removed the collection by hand), an editor's action.
    ("GET", "/api/vector-store-connections/pending-drops"): Rule("read:workspace"),
    ("DELETE", "/api/vector-store-connections/pending-drops/{drop_id}"): Rule("write:knowledge"),
    # P6.4 "Sync now": editor, like reindex. It starts ingests and can spend
    # on embeddings, so it is a write however cheap an unchanged run turns out.
    # P1.2 playground: POST because a query with filters does not belong in a
    # URL, but it *reads* — it writes nothing and spends only an embedding of
    # the query. Viewer, matching `GET /{kb_id}/documents`: anyone who may read
    # what the KB contains may ask it a question. Making it editor would put
    # "check what the agent will actually find" out of reach of exactly the
    # people who need to check it.
    ("POST", "/api/knowledge-bases/{kb_id}/search"): Rule("read:workspace"),
    ("POST", "/api/knowledge-bases/{kb_id}/health"): Rule("read:workspace"),
    # G1: drafting a starter golden set writes nothing, but it spends a model
    # call per passage — editor, like the other actions that cost money.
    ("POST", "/api/knowledge-bases/{kb_id}/golden-set"): Rule("write:knowledge"),
    # -- asset library (P14) — workspace binary content, an editor surface -----
    ("GET", "/api/assets"): Rule("read:assets"),
    ("POST", "/api/assets"): Rule("write:assets"),
    ("GET", "/api/assets/groups"): Rule("read:assets"),
    ("GET", "/api/assets/facets"): Rule("read:assets"),
    ("GET", "/api/assets/folders"): Rule("read:assets"),
    ("GET", "/api/assets/trash"): Rule("read:assets"),
    ("GET", "/api/assets/retention"): Rule("read:assets"),
    ("PUT", "/api/assets/retention"): Rule("write:settings"),
    ("GET", "/api/assets/delete-impact"): Rule("read:assets"),
    ("POST", "/api/assets/bulk-delete"): Rule("write:assets"),
    ("POST", "/api/assets/trash/empty"): Rule("write:assets"),
    ("POST", "/api/assets/{asset_id}/restore"): Rule("write:assets"),
    ("GET", "/api/assets/{asset_id}"): Rule("read:assets"),
    ("GET", "/api/assets/{asset_id}/content"): Rule("read:assets"),
    ("PATCH", "/api/assets/{asset_id}"): Rule("write:assets"),
    ("DELETE", "/api/assets/{asset_id}"): Rule("write:assets"),
    # -- MCP servers (P5.5) — supply-chain controls are admin (SEC-F4) --------
    ("GET", "/api/mcp-servers"): Rule("read:workspace"),
    ("GET", "/api/mcp-servers/rollup"): Rule("read:workspace"),
    ("GET", "/api/mcp-servers/{server_id}"): Rule("read:workspace"),
    ("GET", "/api/mcp-servers/{server_id}/usage"): Rule("read:workspace"),
    ("POST", "/api/mcp-servers"): Rule("write:tools"),
    ("PATCH", "/api/mcp-servers/{server_id}"): Rule("write:tools"),
    ("DELETE", "/api/mcp-servers/{server_id}"): Rule("write:tools"),
    ("POST", "/api/mcp-servers/{server_id}/approve"): Rule("write:tools"),
    ("POST", "/api/mcp-servers/{server_id}/sync"): Rule("write:tools"),
    # -- memories (P6.5) ------------------------------------------------------
    ("GET", "/api/memories"): Rule("read:end-users"),
    ("DELETE", "/api/memories/{memory_id}"): Rule("manage:end-users"),
    ("GET", "/api/memories/{memory_id}"): Rule("read:end-users"),
    ("PATCH", "/api/memories/{memory_id}"): Rule("manage:end-users"),
    # -- model collections (WS3 §5) — workspace config ------------------------
    ("GET", "/api/model-collections"): Rule("read:workspace"),
    ("POST", "/api/model-collections"): Rule("write:settings"),
    ("DELETE", "/api/model-collections/{collection_id}"): Rule("write:settings"),
    ("PATCH", "/api/model-collections/{collection_id}"): Rule("write:settings"),
    ("PUT", "/api/model-collections/{collection_id}/members"): Rule("write:settings"),
    # -- model profiles + pricing (P4.1) — workspace config --------------------
    ("GET", "/api/models"): Rule("read:workspace"),
    ("POST", "/api/models"): Rule("write:settings"),
    ("GET", "/api/models/pricing"): Rule("read:workspace"),
    # T15: which models this workspace ran that nothing could price. Viewer,
    # like the spend figures it explains — a reader who can see "6 calls could
    # not be priced" can see which six.
    ("GET", "/api/models/pricing/unpriced"): Rule("read:workspace"),
    ("POST", "/api/models/pricing"): Rule("write:settings"),
    ("PUT", "/api/models/pricing/{pricing_id}"): Rule("write:settings"),
    ("DELETE", "/api/models/pricing/{pricing_id}"): Rule("write:settings"),
    ("DELETE", "/api/models/{profile_id}"): Rule("write:settings"),
    ("PUT", "/api/models/{profile_id}"): Rule("write:settings"),
    ("POST", "/api/models/{profile_id}/test"): Rule("write:settings"),
    # -- node manifests (P2.2) ------------------------------------------------
    ("GET", "/api/node-types"): Rule("read:workspace"),
    # -- personas (P4.7) ------------------------------------------------------
    ("GET", "/api/personas"): Rule("read:workspace"),
    ("POST", "/api/personas"): Rule("write:agents"),
    ("DELETE", "/api/personas/{persona_id}"): Rule("write:agents"),
    ("PATCH", "/api/personas/{persona_id}"): Rule("write:agents"),
    # -- plugins (P5.7) — enable/disable is workspace config ------------------
    ("GET", "/api/plugins"): Rule("read:workspace"),
    ("PATCH", "/api/plugins/{plugin_name}"): Rule("write:settings"),
    # -- policies (P4.7/P7.2) — the mandatory-policy gate stays in-handler ----
    ("GET", "/api/policies"): Rule("read:workspace"),
    ("POST", "/api/policies"): Rule("write:policies"),
    ("POST", "/api/policies/preview"): Rule("write:policies"),
    ("DELETE", "/api/policies/{policy_id}"): Rule("write:policies"),
    ("PATCH", "/api/policies/{policy_id}"): Rule("write:policies"),
    ("GET", "/api/policies/{policy_id}/versions"): Rule("read:workspace"),
    ("GET", "/api/policies/{policy_id}/versions/{version}"): Rule("read:workspace"),
    # -- privacy (P6.8 GDPR erase) ---------------------------------------------
    ("POST", "/api/privacy/erase/{end_user_id}"): Rule("erase:data"),
    # -- observability (OB-T4) --------------------------------------------------
    # Status and config are read-only facts about the workspace; changing them
    # is admin work — turning prompt capture on changes who can read what.
    ("GET", "/api/observability/status"): Rule("read:workspace"),
    ("GET", "/api/observability/config"): Rule("read:workspace"),
    ("PUT", "/api/observability/config"): Rule("write:settings"),
    ("POST", "/api/observability/test-trace"): Rule("write:settings"),
    # -- runs (P2.7) ------------------------------------------------------------
    ("GET", "/api/runs"): Rule("read:runs"),
    # Chat run grouping A2: the same list with each conversation folded into a row.
    ("GET", "/api/runs/grouped"): Rule("read:runs"),
    ("GET", "/api/runs/{run_id}"): Rule("read:runs"),
    # OB-T1: the persisted trace reads like the step list it belongs to.
    ("GET", "/api/runs/{run_id}/events"): Rule("read:runs"),
    # OB-T2/OB-D2: prompt visibility equals step-output visibility.
    ("GET", "/api/runs/{run_id}/events/{seq}/payload"): Rule("read:runs"),
    ("GET", "/api/runs/{run_id}/nodes/{node_id}/output"): Rule("read:runs"),
    # V4.3: what an approval gate showed its reviewer is a step's output by
    # another name — the same visibility, even though deciding needs an editor.
    ("GET", "/api/runs/{run_id}/approval-attachments/{binary_id}"): Rule("read:runs"),
    ("GET", "/api/runs/{run_id}/definition"): Rule("read:runs"),
    ("GET", "/api/runs/{run_id}/output"): Rule("read:runs"),
    # Approving is an operational act on a run, not a config change: the same
    # rung as answering a crew's chat, and for the same reason — a viewer reads
    # what happened, an editor decides what happens next.
    ("POST", "/api/runs/{run_id}/human"): Rule("run:flow"),
    # Same rung as approving: stopping a run is an operational act a viewer
    # does not get to take.
    ("POST", "/api/runs/{run_id}/cancel"): Rule("run:flow"),
    ("GET", "/api/runs/{run_id}/steps"): Rule("read:runs"),
    ("GET", "/api/runs/{run_id}/stream"): Rule("read:runs"),
    # -- global search (search-box S2) — a read across the indexed content;
    # the handler narrows workflows and runs by project (`list_scope`) and
    # only looks runs up for a principal holding `read:runs`.
    ("GET", "/api/search"): Rule("read:workspace"),
    # Recents are the member's own opens, read through the same narrowing; the
    # POST records an open, a read-level act (it 404s on what they can't see).
    ("GET", "/api/search/recent"): Rule("read:workspace"),
    ("POST", "/api/search/recent"): Rule("read:workspace"),
    # -- skills (P4.8) ----------------------------------------------------------
    ("GET", "/api/skills"): Rule("read:workspace"),
    ("POST", "/api/skills"): Rule("write:skills"),
    ("POST", "/api/skills/import-source"): Rule("write:skills"),
    ("DELETE", "/api/skills/{skill_id}"): Rule("write:skills"),
    ("PATCH", "/api/skills/{skill_id}"): Rule("write:skills"),
    # Drafting with a model spends the workspace's model budget and produces
    # content headed for the editor — an editor's job, even though neither route
    # writes a row.
    ("POST", "/api/skills/generate"): Rule("write:skills"),
    ("POST", "/api/skills/refine"): Rule("write:skills"),
    # History is read-only reference material — a viewer may see what a skill
    # used to say; putting an old version back is an edit.
    ("GET", "/api/skills/{skill_id}/versions"): Rule("read:workspace"),
    ("GET", "/api/skills/{skill_id}/versions/{version}"): Rule("read:workspace"),
    ("POST", "/api/skills/{skill_id}/versions/{version}/restore"): Rule("write:skills"),
    # Checking and previewing an upstream update read; importing one writes a
    # new version. All three make a network call on the user's behalf, so none
    # of them is open to a viewer's page load by accident.
    ("POST", "/api/skills/{skill_id}/check-upstream"): Rule("write:skills"),
    ("POST", "/api/skills/{skill_id}/preview-update"): Rule("write:skills"),
    ("POST", "/api/skills/{skill_id}/import-update"): Rule("write:skills"),
    # -- templates (P9.4) — import creates drafts, an editor concern ----------
    ("GET", "/api/templates/gallery"): Rule("read:workspace"),
    ("POST", "/api/templates/import"): Rule("write:templates"),
    ("POST", "/api/templates/inspect"): Rule("write:templates"),
    # -- catalog (templates-page A3) — read-only, so viewer like the gallery --
    ("GET", "/api/templates/catalog"): Rule("read:workspace"),
    ("GET", "/api/templates/{source}/{name}"): Rule("read:workspace"),
    # -- template provenance (A1-A4) — read-only, so viewer like every other GET
    # -- workspace catalog (templates-page B1) — publishing is an editor act,
    #    and the row-level "publisher or admin" rule is enforced in-handler ---
    ("POST", "/api/templates/publish"): Rule("write:templates"),
    ("DELETE", "/api/templates/workspace/{template_id}"): Rule("write:templates"),
    ("GET", "/api/templates/installs"): Rule("read:workspace"),
    ("GET", "/api/templates/installs/{install_id}"): Rule("read:workspace"),
    ("GET", "/api/templates/origin/{kind}/{resource_id}"): Rule("read:workspace"),
    # -- community catalog (templates-page C1) — the read is viewer because the
    #    catalog page renders a different empty state when the tiers are off
    #    than when they are merely empty, so every member must be able to ask.
    #    The write is `admin` per §01 §6: turning it on is what decides this
    #    workspace talks to a third party at all, and the URL override decides
    #    *which* third party. Audited on both outcomes.
    ("GET", "/api/templates/registry"): Rule("read:workspace"),
    ("PUT", "/api/templates/registry"): Rule("manage:templates"),
    # -- tools (P5.5) — `side_effecting`/egress flips are admin (SEC-F4) -------
    ("GET", "/api/tools"): Rule("read:workspace"),
    ("PATCH", "/api/tools/{tool_id}"): Rule("write:tools"),
    ("POST", "/api/tools/{tool_id}/test"): Rule("run:flow"),
    # -- vector stores (P6.3) ----------------------------------------------------
    # -- extensions (G9, §17.8) — listing matches /api/vector-stores. A probe
    # opens a connection using a workspace credential, so it is admin. ---------
    ("GET", "/api/extensions"): Rule("read:workspace"),
    # B5: a read-only inventory of what `tamtree new` can scaffold — §17.8's
    # capability matrix and the command strings that go with it. No workspace
    # data, no secret, and nothing an operator has to be trusted to see: the same
    # answers are in the public docs. Viewer, like the listing above.
    ("GET", "/api/extensions/scaffolds"): Rule("read:workspace"),
    ("POST", "/api/extensions/{family}/{name}/probe"): Rule("write:settings"),
    # §17.2: the brand icon a plugin bundles. Viewer, like the listing it draws
    # beside — it is a logo an installed plugin shipped, carries no workspace
    # data and no secret, and anyone who can see the palette can already see the
    # extension's name and description next to it.
    ("GET", "/api/extensions/{family}/{name}/icon"): Rule("read:workspace"),
    # H5: filling a dropdown is part of *configuring* a source, and the save it
    # feeds — `POST /api/knowledge-bases/{kb_id}/documents` — is editor. Admin
    # here would leave an editor staring at a required field they could populate
    # only by typing an opaque id, which is the state this endpoint exists to
    # end. Unlike the probe it returns no vendor data, only the value/label pairs
    # of a list the editor is about to choose from — and reingest already spends
    # the same credential at editor level.
    ("POST", "/api/extensions/{family}/{name}/options/{param}"): Rule("write:knowledge"),
    # -- workspace administration (P9.3) — owner rules enforced in-handler ----
    ("GET", "/api/audit"): Rule("read:audit"),
    ("GET", "/api/workspaces"): _ANY,
    ("PATCH", "/api/workspaces"): Rule("write:settings"),
    # WM4/WM5: any member may create a workspace (the instance setting is the
    # gate, not the role) or leave one they belong to (self-service; removing
    # *others* stays the admin DELETE members route).
    ("POST", "/api/workspaces"): _ANY,
    ("POST", "/api/workspaces/leave"): _ANY,
    # WM9: delete is admin in the matrix, then owner-only + typed-name confirm
    # in-handler (the invite-creation precedent for owner rules the matrix can't
    # express).
    ("DELETE", "/api/workspaces"): Rule("write:settings"),
    ("GET", "/api/workspaces/invites"): Rule("manage:members"),
    ("POST", "/api/workspaces/invites"): Rule("manage:members"),
    ("DELETE", "/api/workspaces/invites/{invite_id}"): Rule("manage:members"),
    ("GET", "/api/workspaces/members"): Rule("manage:members"),
    ("POST", "/api/workspaces/members"): Rule("manage:members"),
    ("DELETE", "/api/workspaces/members/{user_id}"): Rule("manage:members"),
    ("PATCH", "/api/workspaces/members/{user_id}"): Rule("manage:members"),
    # Owner only: it lowers the bar to a member's account.
    ("POST", "/api/workspaces/members/{user_id}/mfa/reset"): Rule("grant:admin"),
}


# -- phase 2 classification (A6, `03-catalogue.md` section 7) --------------------
#
# What a principal holding a project-kind permission on some projects only may
# do on a route with no resource in its path. Kept as sets beside the table so
# the classification reads in one place; applied to the rows below.

#: Aggregates across flows or runs that a project member does not plainly
#: need.
WIDE_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/guardrail-events"),
        ("GET", "/api/feedback"),
        ("GET", "/api/guardrails/stats"),
        ("GET", "/api/guardrails/summary"),
        ("GET", "/api/guardrails/drift-alerts"),
        ("GET", "/api/agents/{agent_id}/usage"),
        ("GET", "/api/knowledge-bases/{kb_id}/usage"),
        ("GET", "/api/mcp-servers/rollup"),
        ("GET", "/api/mcp-servers/{server_id}/usage"),
        ("GET", "/api/observability/status"),
        ("GET", "/api/templates/installs"),
        ("GET", "/api/templates/installs/{install_id}"),
        ("GET", "/api/templates/origin/{kind}/{resource_id}"),
        ("GET", "/api/assets/retention"),
        ("GET", "/api/digests"),
    }
)

#: Reads, or uses, of shared resources only (AD2: agents, credentials,
#: knowledge, models and the catalogues stay shared; a project member may use
#: them but not change them).
SHARED_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/agents"),
        ("GET", "/api/agents/builtin-tools"),
        ("GET", "/api/app-runtime"),
        ("GET", "/api/credentials"),
        ("GET", "/api/credentials/types"),
        ("GET", "/api/eval-suites/judge-profile"),
        ("GET", "/api/eval-suites/online-config"),
        ("GET", "/api/extensions"),
        ("GET", "/api/extensions/scaffolds"),
        ("GET", "/api/extensions/{family}/{name}/icon"),
        ("GET", "/api/functions/aws/setup"),
        ("POST", "/api/functions/describe"),
        ("GET", "/api/functions/list"),
        ("GET", "/api/guardrails"),
        ("GET", "/api/guardrails/drift-config"),
        ("GET", "/api/guardrails/judge-profile"),
        ("GET", "/api/knowledge-bases"),
        ("GET", "/api/mcp-servers"),
        ("GET", "/api/model-collections"),
        ("GET", "/api/models"),
        ("GET", "/api/models/pricing"),
        ("GET", "/api/models/pricing/unpriced"),
        ("GET", "/api/node-types"),
        ("GET", "/api/observability/config"),
        ("GET", "/api/personas"),
        ("GET", "/api/plugins"),
        ("GET", "/api/policies"),
        ("POST", "/api/records/inspect"),
        ("GET", "/api/skills"),
        ("GET", "/api/tags"),
        ("GET", "/api/templates/catalog"),
        ("GET", "/api/templates/gallery"),
        ("GET", "/api/templates/registry"),
        ("GET", "/api/templates/{source}/{name}"),
        ("GET", "/api/vector-store-connections"),
    }
)

#: The handler scopes these to the caller's projects: a listing filter
#: (`project_filter`) or a check on the target named in the body.
HANDLER_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/flows"),
        ("POST", "/api/flows"),
        ("GET", "/api/flows/rollup"),
        ("GET", "/api/folders"),
        ("POST", "/api/folders"),
        ("GET", "/api/projects"),
        ("GET", "/api/runs"),
        ("GET", "/api/runs/grouped"),
        ("GET", "/api/widgets"),
        ("POST", "/api/widgets"),
        ("GET", "/api/change-proposals"),
        ("POST", "/api/change-proposals"),
        ("GET", "/api/eval-suites"),
        ("GET", "/api/triggers/attention"),
        ("POST", "/api/conversations"),
        ("GET", "/api/tools"),
    }
)
# Not classified, so refused for a partial holder until a later task opens
# them: the asset routes (many-to-many with runs, Q1) and `POST /api/assets`.

for _key in WIDE_ROUTES:
    ROUTE_TABLE[_key] = replace(ROUTE_TABLE[_key], wide=True)
for _key in SHARED_ROUTES:
    ROUTE_TABLE[_key] = replace(ROUTE_TABLE[_key], partial="shared")
for _key in HANDLER_ROUTES:
    ROUTE_TABLE[_key] = replace(ROUTE_TABLE[_key], partial="handler")
del _key


def register_routes(rows: Mapping[tuple[str, str], Rule]) -> None:
    """Add `/api` route rows for a trusted extension's routes (contract 3.7).

    Called before `freeze()`, which `create_app` runs before plugins load, so
    no plugin can widen the table. Refuses a key already in the table or
    exempt from it, and a permission the catalogue does not know; nothing is
    added unless every row is valid."""
    if is_frozen():
        raise CatalogueFrozenError("the route table is frozen")
    rows = dict(rows)
    taken = sorted(key for key in rows if key in ROUTE_TABLE or key in STUDIO_AUTHZ_EXEMPT)
    if taken:
        raise ValueError(f"route rows already defined: {taken}")
    unknown = sorted({rule.permission for rule in rows.values()} - CATALOGUE.keys() - {ANY_MEMBER})
    if unknown:
        raise ValueError(f"route rows name unknown permissions: {unknown}")
    ROUTE_TABLE.update(rows)


_EXTENSION_PREFIX = "/api/x"


@dataclass
class _Installed:
    """What `install_extension_authorization` added, so a test can swap the
    installed extension (`_swap_extension_authorization`)."""

    name: str | None = None
    permissions: tuple[str, ...] = ()
    routes: tuple[tuple[str, str], ...] = ()
    path_params: tuple[str, ...] = ()
    #: Routes whose handler writes its own audit row (`audited_by_handler`).
    handler_audited: frozenset[tuple[str, str]] = frozenset()


_INSTALLED = _Installed()


def _extension_rules(name: str, spec: ExtensionAuthorization) -> dict[tuple[str, str], Rule]:
    rows: dict[tuple[str, str], Rule] = {}
    for route in spec.routes:
        if not route.path.startswith("/"):
            raise ValueError(f"extension route {route.path!r} must start with '/'")
        key = (route.method.upper(), f"{_EXTENSION_PREFIX}/{name}{route.path}")
        if key in rows:
            raise ValueError(f"extension route {key} is listed twice")
        rows[key] = Rule(route.permission, wide=route.wide, partial=route.partial)
    return rows


def _check_path_params(params: Mapping[str, str | None]) -> None:
    for param, type_name in params.items():
        if type_name is not None and type_name not in RESOURCE_TYPES:
            raise ValueError(
                f"extension path parameter {param!r} names unknown resource type {type_name!r}"
            )
        if param in PATH_PARAMS and PATH_PARAMS[param] != type_name:
            raise ValueError(
                f"extension path parameter {param!r} is already {PATH_PARAMS[param]!r}"
            )


def install_extension_authorization(name: str, spec: ExtensionAuthorization) -> None:
    """Add an application extension's permissions, route rows and path
    parameters (contract 3.7). `create_app` calls it before `freeze()`, so it
    raises once the catalogue is closed. Each row's path is prefixed with
    `/api/x/{name}`, where the extension's routers mount."""
    if is_frozen():
        raise CatalogueFrozenError("extension authorization must be installed before freeze()")
    rows = _extension_rules(name, spec)
    _check_path_params(spec.path_params)
    by_role: dict[str | None, list[Permission]] = {}
    for perm in spec.permissions:
        by_role.setdefault(perm.min_role, []).append(
            Permission(perm.name, perm.kind, perm.area, perm.description)
        )
    for min_role, perms in by_role.items():
        register_permissions(perms, min_role=min_role)
    register_routes(rows)
    added = {p: t for p, t in spec.path_params.items() if p not in PATH_PARAMS}
    PATH_PARAMS.update(added)
    _INSTALLED.name = name
    _INSTALLED.permissions = tuple(perm.name for perm in spec.permissions)
    _INSTALLED.routes = tuple(rows)
    _INSTALLED.path_params = tuple(added)
    _INSTALLED.handler_audited = frozenset(
        (route.method.upper(), f"{_EXTENSION_PREFIX}/{name}{route.path}")
        for route in spec.routes
        if route.audited_by_handler
    )


def installed_extension_name() -> str | None:
    """The extension whose authorization is installed, if any."""
    return _INSTALLED.name


def extension_handler_audited() -> frozenset[tuple[str, str]]:
    """The installed extension's routes that audit themselves, as
    `(METHOD, path_format)` keys: the audit sweep's `HANDLER_OWNED` for them."""
    return _INSTALLED.handler_audited


def _swap_extension_authorization(name: str | None, spec: ExtensionAuthorization | None) -> None:
    """Tests only (`override_application_extension`): withdraw what the
    installed extension added and install another, ignoring the freeze. The
    application never calls this; it installs once, before `freeze()`."""
    for key in _INSTALLED.routes:
        ROUTE_TABLE.pop(key, None)
    for param in _INSTALLED.path_params:
        PATH_PARAMS.pop(param, None)
    _withdraw_permissions(_INSTALLED.permissions)
    _INSTALLED.name = None
    _INSTALLED.permissions = _INSTALLED.routes = _INSTALLED.path_params = ()
    _INSTALLED.handler_audited = frozenset()
    if name is None or spec is None:
        return
    with _unfrozen():
        install_extension_authorization(name, spec)


#: Path parameter -> resource type (a `RESOURCE_TYPES` key) or `None` (not a
#: resource: a child looked up under its parent, or a name). Every parameter
#: of every mounted `/api` and `/v1` route is a key (the bijection test in
#: `test_authz_resources.py`); a parameter missing here is denied by the gate.
#: Content: `03-catalogue.md` section 6 of the acl-framework subproject.
PATH_PARAMS: dict[str, str | None] = {
    # project-bearing and inheriting (their project comes from a flow)
    "flow_id": "flow",
    "folder_id": "folder",
    "project_id": "project",
    "run_id": "run",
    "conversation_id": "conversation",
    "proposal_id": "change_proposal",
    "widget_id": "widget",
    "trigger_id": "trigger",
    "suite_id": "eval_suite",
    "event_id": "guardrail_event",
    "tool_id": "tool",
    "asset_id": "asset",
    # shared: no project
    "agent_id": "agent",
    "persona_id": "persona",
    "skill_id": "skill",
    "kb_id": "knowledge_base",
    "credential_id": "credential",
    "profile_id": "profile",
    "collection_id": "model_collection",
    "pricing_id": "model_pricing",
    "connection_id": "connection",
    "server_id": "mcp_server",
    "policy_id": "policy",
    "tag_id": "tag",
    "template_id": "template",
    "install_id": "template_install",
    "app_id": "app",
    "key_id": "api_key",
    "end_user_id": "end_user",
    "memory_id": "memory",
    # children of the root parameter, looked up under it by the handler
    "revision_id": None,
    "version": None,
    "node_id": None,
    "turn_id": None,
    "seq": None,
    "binary_id": None,
    "case_id": None,
    "eval_run_id": None,
    "document_id": None,
    # Knowledge indexing 4.7: a saved test question, under its knowledge base
    # in the path, like a document.
    "question_id": None,
    "step_id": None,
    "param": None,
    # workspace-level, or a name
    "user_id": None,
    "invite_id": None,
    "detector": None,
    "family": None,
    "name": None,
    "source": None,
    "kind": None,
    "resource_id": None,
    "plugin_name": None,
    "node_type": None,
    # The caller's own sign-in: a configured provider's id, and one of the
    # caller's linked identities (checked against the session user in-handler).
    "provider_id": None,
    "identity_id": None,
    # Knowledge indexing 2.4/3.4: a collection a drop could not remove, which
    # belongs to the workspace (its connection may be gone).
    "drop_id": None,
    # ADR D3: a collection's own name in the store, read through a connection
    # that is already checked as this workspace's.
    "collection": None,
}


def _deny(request: Request, permission: str, message: str | None = None) -> ApiError:
    request.state.authz_denied = True  # the P9.5 audit sweep records the attempt
    request.state.authz_permission = permission
    return ApiError(
        403, "forbidden", message or f"This action requires the '{permission}' permission"
    )


async def enforce(request: Request, authz: "Authz", rule: Rule) -> None:
    """The route gate for both surfaces. With a policy whose grants never vary
    by project (the core's), it is a set lookup and no query."""
    if rule.permission == ANY_MEMBER:
        return
    if not authz.can(rule.permission):
        raise _deny(request, rule.permission)
    if authz.wide(rule.permission) or not authz.resource_scoped:
        return
    if rule.wide:
        # Held on some projects only, and this route is workspace-wide.
        raise _deny(request, rule.permission)
    # Held on some projects only: decide from the route's target (A5).
    await _enforce_target(request, authz, rule)


def _path_param_names(request: Request) -> list[str]:
    route = request.scope.get("route")
    path_format = getattr(route, "path_format", None)
    if not isinstance(path_format, str):
        return list(request.path_params)
    return re.findall(r"\{(\w+)", path_format)


async def _enforce_target(request: Request, authz: "Authz", rule: Rule) -> None:
    """The target check for a principal holding `permission` on some
    projects only. The root is the first path parameter whose type has a
    project; only it is checked here (a second resource-typed parameter is the
    handler's to check, `03-catalogue.md` section 9).

    A route whose parameters are all shared resources is allowed: the
    permission is held, and a shared resource has no project. A route with no
    resource parameter (a listing, a create, a body-targeted write) follows
    `rule.partial`."""
    permission = rule.permission
    types = authz._types()
    shared = False
    for name in _path_param_names(request):
        if name not in PATH_PARAMS:
            raise _deny(request, permission, f"Path parameter '{name}' is not classified")
        type_name = PATH_PARAMS[name]
        if type_name is None:
            continue
        rtype = types.get(type_name)
        if rtype is None:
            raise _deny(request, permission, f"Resource type '{type_name}' is not registered")
        if not rtype.project_bearing:
            shared = True
            continue
        await _require_on_target(request, authz, permission, rtype, request.path_params[name])
        return
    if shared or rule.partial != "deny":
        return
    raise _deny(request, permission, "This route needs the permission on the whole workspace")


async def _require_on_target(
    request: Request, authz: "Authz", permission: str, rtype: "ResourceType", resource_id: str
) -> None:
    """Find the target's project(s) and require `permission` on one of them.

    A row with `linked` false is a resource of an inheriting type that hangs
    off no flow (an eval suite of its own, a tool not backed by a flow): it is
    shared, so holding the permission anywhere is enough. No row at all (a
    missing id, or an asset no run links) leaves only workspace-wide holders,
    who returned before this: 404, so existence does not leak."""
    try:
        uuid.UUID(str(resource_id))
    except ValueError:
        raise authz._deny(
            404, "not_found", f"{rtype.name} {resource_id} not found", permission
        ) from None
    assert rtype.project_sql is not None
    deps = base_deps(request)
    async with deps.db.begin() as conn:
        await set_tenant(conn, authz.ctx.workspace_id)
        rows = (await conn.execute(text(rtype.project_sql), {"id": str(resource_id)})).all()
    if any(not row.linked for row in rows):
        return
    refs = [
        ResourceRef(rtype.name, str(resource_id), str(row.project_id) if row.project_id else None)
        for row in rows
    ] or [ResourceRef(rtype.name, str(resource_id), None)]
    if any(authz.can_on(permission, ref) for ref in refs):
        return
    readable = [ref for ref in refs if authz.can_on(rtype.read, ref)]
    authz.require(permission, readable[0] if readable else refs[0])


def route_template(request: Request, route: APIRoute) -> str:
    """The matched route's full path template.

    An application extension's routers are mounted with a prefix, and FastAPI
    includes a prefixed router lazily: the matched route's `path_format` is
    then the router's own (`/things/{thing_id}`). The prefix is
    `/api/x/{name}`, and a name has no slash, so it is the request path's
    first three segments."""
    template = route.path_format
    if template.startswith("/api") or not request.url.path.startswith(f"{_EXTENSION_PREFIX}/"):
        return template
    prefix = "/".join(request.url.path.split("/")[:4])
    return f"{prefix}{template}"


async def enforce_studio_authz(
    request: Request,
    ctx: Annotated[WorkspaceContext, Depends(require_workspace)],
) -> WorkspaceContext:
    """The route gate, attached to every studio router in `create_app`, and
    to every router an application extension mounts under `/api/x/{name}`.

    Looks the matched route up in `ROUTE_TABLE` and enforces its `Rule`. A
    mounted `/api` route missing from the table is denied outright (default
    deny); the matrix test keeps that unreachable in a green build.
    """
    route = request.scope.get("route")
    if not isinstance(route, APIRoute):  # pragma: no cover - routing always sets it
        raise ApiError(403, "forbidden", "Unresolvable route")
    key = (request.method, route_template(request, route))
    rule = ROUTE_TABLE.get(key)
    if rule is None:
        raise _deny(request, "", "This route is not registered in the authorization matrix")
    await enforce(request, current_authz(request, ctx), rule)
    return ctx


# -- grants and their evaluation (authz-framework A2) ---------------------------
#
# The policy (a hook) says what a member holds; everything below decides from
# that.


class RoleTablePolicy:
    """The core policy: a member holds their fixed role's permissions on the
    whole workspace. No I/O, and grants never vary by project."""

    resource_scoped = False

    async def grants(self, workspace_id: str, user_id: str, role: str | None) -> Grants:
        return Grants(workspace=ROLE_PERMISSIONS.get(role or "", frozenset()))


_ROLE_TABLE_POLICY = RoleTablePolicy()


def is_extended(policy: AuthorizationPolicy) -> bool:
    """Whether `policy` is not the fixed-role table (`Authz.extended`)."""
    return not isinstance(policy, RoleTablePolicy)


def policy_of(registry: PluginRegistry | None) -> AuthorizationPolicy:
    """The registered policy, or the fixed-role table when none is."""
    policy = registry.authorization_policy() if registry is not None else None
    return policy if policy is not None else _ROLE_TABLE_POLICY


_UNKNOWN_LOGGED: set[str] = set()


def _known(names: frozenset[str], where: str) -> frozenset[str]:
    unknown = names - CATALOGUE.keys()
    for name in sorted(unknown - _UNKNOWN_LOGGED):
        _UNKNOWN_LOGGED.add(name)
        logger.warning(
            "authorization policy granted unknown permission %r (%s); ignored", name, where
        )
    return names - unknown if unknown else names


def _sanitize(grants: Grants) -> Grants:
    """Drop names the catalogue does not know, `workspace`-kind names from
    project sets (R2), and project entries left empty."""
    workspace = _known(frozenset(grants.workspace), "workspace")
    by_project: dict[str, frozenset[str]] = {}
    for project_id, names in grants.by_project.items():
        kept = frozenset(
            name
            for name in _known(frozenset(names), "project")
            if CATALOGUE[name].kind == "project"
        )
        if kept:
            by_project[str(project_id)] = kept
    return Grants(workspace=workspace, by_project=by_project)


async def resolve_grants(
    policy: AuthorizationPolicy, workspace_id: str, user_id: str, role: str | None
) -> Grants:
    """The one way to ask a policy: call it, then sanitize. A policy that
    raises, or returns something other than `Grants`, fails the request with
    503 (R6): never a silent fallback to a wider or narrower answer."""
    try:
        grants = await policy.grants(workspace_id, user_id, role)
    except Exception:
        logger.exception("authorization policy failed for workspace %s", workspace_id)
        raise ApiError(
            503, "authz_unavailable", "Access control is unavailable; try again shortly"
        ) from None
    if not isinstance(grants, Grants):
        logger.error("authorization policy returned %s, not Grants", type(grants).__name__)
        raise ApiError(503, "authz_unavailable", "Access control is unavailable; try again shortly")
    sanitized = _sanitize(grants)
    if not getattr(policy, "resource_scoped", False) and sanitized.by_project:
        # SEC8 (security sweep S7): a policy that is not resource-scoped never
        # has its project grants checked against a target (`enforce` allows
        # without one), so a project grant would act as a workspace-wide one.
        # Dropped, loudly, rather than honoured.
        logger.warning(
            "authorization policy %s is not resource-scoped but returned project grants;"
            " ignoring them",
            type(policy).__name__,
        )
        sanitized = Grants(workspace=sanitized.workspace)
    return sanitized


@dataclass(frozen=True)
class ResourceType:
    name: str
    #: The permission that makes a resource of this type visible.
    read: str
    #: SQL returning `project_id` for `:id`; `None` for a shared type.
    project_sql: str | None = None

    @property
    def project_bearing(self) -> bool:
        return self.project_sql is not None


def _via_flow(table: str) -> str:
    """Project SQL for a type whose project is its flow's (an inheriting type).
    `linked` is false when the row has no flow: then it is shared."""
    return (
        "SELECT d.project_id, x.flow_id IS NOT NULL AS linked"
        f" FROM {table} x LEFT JOIN flows f ON f.id = x.flow_id"
        " LEFT JOIN folders d ON d.id = f.folder_id WHERE x.id = :id"
    )


_PROJECT_SQL: dict[str, str] = {
    # A flow's project is its folder's (R4 keeps a folder tree in one
    # project); an unfiled flow has none.
    "flow": (
        "SELECT d.project_id, true AS linked FROM flows f"
        " LEFT JOIN folders d ON d.id = f.folder_id WHERE f.id = :id"
    ),
    "folder": "SELECT project_id, true AS linked FROM folders WHERE id = :id",
    "project": "SELECT id AS project_id, true AS linked FROM projects WHERE id = :id",
    "run": _via_flow("runs"),
    "conversation": _via_flow("conversations"),
    "change_proposal": _via_flow("change_proposals"),
    "widget": _via_flow("widgets"),
    "trigger": _via_flow("triggers"),
    "eval_suite": _via_flow("eval_suites"),
    "guardrail_event": _via_flow("guardrail_events"),
    "tool": _via_flow("tools"),
    # Q1: assets are many-to-many with runs. Visible through any linked run's
    # project; an asset no run links has no row, so workspace-wide only.
    "asset": (
        "SELECT d.project_id, true AS linked FROM run_assets ra"
        " JOIN runs r ON r.id = ra.run_id JOIN flows f ON f.id = r.flow_id"
        " LEFT JOIN folders d ON d.id = f.folder_id WHERE ra.asset_id = :id"
    ),
}

_READ: dict[str, str] = {
    "run": "read:runs",
    "conversation": "read:runs",
    "trigger": "read:runs",
    "guardrail_event": "read:runs",
    "asset": "read:assets",
    "app": "read:apps",
    "api_key": "manage:keys",
    "end_user": "read:end-users",
    "memory": "read:end-users",
}

#: Every resource type a route can address (`03-catalogue.md` section 6). A
#: type with `project_sql` is project-bearing or inheriting; the rest are
#: shared. Read only when the policy is resource-scoped.
RESOURCE_TYPES: dict[str, ResourceType] = {
    name: ResourceType(
        name=name, read=_READ.get(name, "read:workspace"), project_sql=_PROJECT_SQL.get(name)
    )
    for name in sorted({t for t in PATH_PARAMS.values() if t is not None})
}


@dataclass(frozen=True)
class ResourceRef:
    type: str  # a key of RESOURCE_TYPES
    id: str
    project_id: str | None  # None: not in a project


@dataclass(frozen=True)
class ListScope:
    """What a listing may return. Built only by `Authz.list_scope`."""

    all: bool
    project_ids: tuple[str, ...]


@dataclass(frozen=True)
class Authz:
    """One principal's grants in one workspace, and the only place access is
    decided from them. `grants` must come from `resolve_grants`."""

    ctx: WorkspaceContext
    grants: Grants
    resource_scoped: bool
    request: Request | None = None
    resource_types: Mapping[str, ResourceType] | None = None
    #: A policy other than the fixed-role table is registered (an
    #: application extension's): grants may come from somewhere other than
    #: the member's role, so a member may be stored with the role `none`.
    extended: bool = False

    def _types(self) -> Mapping[str, ResourceType]:
        return RESOURCE_TYPES if self.resource_types is None else self.resource_types

    def wide(self, permission: str) -> bool:
        """Held on the whole workspace."""
        return permission in CATALOGUE and permission in self.grants.workspace

    def can(self, permission: str) -> bool:
        """Held anywhere: workspace-wide, or (project kind) on some project."""
        perm = CATALOGUE.get(permission)
        if perm is None:
            return False
        if permission in self.grants.workspace:
            return True
        return perm.kind == "project" and any(
            permission in names for names in self.grants.by_project.values()
        )

    def can_on(self, permission: str, ref: ResourceRef) -> bool:
        """Held for this target. An unknown resource type is refused."""
        perm = CATALOGUE.get(permission)
        if perm is None:
            return False
        if permission in self.grants.workspace:
            return True
        if perm.kind == "workspace":
            return False
        rtype = self._types().get(ref.type)
        if rtype is None:
            return False
        if not rtype.project_bearing:
            return self.can(permission)
        if ref.project_id is None:
            return False
        return permission in self.grants.by_project.get(ref.project_id, frozenset())

    def held(self) -> list[str]:
        """Every catalogue permission held anywhere, sorted: what the studio is
        told (`MeOut.permissions`) and decides its controls from."""
        return sorted(name for name in CATALOGUE if self.can(name))

    def list_scope(self, permission: str) -> ListScope:
        if self.wide(permission):
            return ListScope(all=True, project_ids=())
        if permission not in CATALOGUE or CATALOGUE[permission].kind != "project":
            return ListScope(all=False, project_ids=())
        held = sorted(p for p, names in self.grants.by_project.items() if permission in names)
        return ListScope(all=False, project_ids=tuple(held))

    def _deny(self, status: int, code: str, message: str, permission: str) -> ApiError:
        if self.request is not None:
            self.request.state.authz_denied = True  # the P9.5 audit sweep records it
            self.request.state.authz_permission = permission
        return ApiError(status, code, message)

    def require(self, permission: str, ref: ResourceRef | None = None) -> None:
        """Raise unless `permission` is held (for `ref`, when given). A target
        the principal cannot even read answers 404, so its existence does not
        leak; one they can read but not act on answers 403 (R6)."""
        if ref is None:
            if self.can(permission):
                return
            raise self._deny(
                403, "forbidden", f"This action requires the '{permission}' permission", permission
            )
        if self.can_on(permission, ref):
            return
        rtype = self._types().get(ref.type)
        if rtype is None or not self.can_on(rtype.read, ref):
            raise self._deny(404, "not_found", f"{ref.type} {ref.id} not found", permission)
        raise self._deny(
            403, "forbidden", f"This action requires the '{permission}' permission", permission
        )


# -- listing filters (A6) -------------------------------------------------------
#
# One SQL condition per shape of listing, for `Authz.list_scope`, to be ANDed
# into the listing's WHERE. `TRUE` when the caller holds the permission
# workspace-wide (always, under the core's role table), `FALSE` when they hold
# it on no project, otherwise a semi-join on the projects they hold it on. An
# unfiled flow (no folder, so no project) is visible only to workspace-wide
# holders.

_IN_PROJECTS = "SELECT id FROM folders WHERE project_id = ANY(CAST(:authz_project_ids AS uuid[]))"


def _scoped(authz: "Authz | None", permission: str, clause: str) -> tuple[str, dict[str, object]]:
    if authz is None:  # `/v1` injected mode: no key, no principal to limit
        return "TRUE", {}
    scope = authz.list_scope(permission)
    if scope.all:
        return "TRUE", {}
    if not scope.project_ids:
        return "FALSE", {}
    return clause, {"authz_project_ids": list(scope.project_ids)}


def folder_filter(
    authz: "Authz | None", permission: str, folder_col: str
) -> tuple[str, dict[str, object]]:
    """For rows that carry a folder id (flows: `f.folder_id`)."""
    return _scoped(authz, permission, f"{folder_col} IN ({_IN_PROJECTS})")


def flow_filter(
    authz: "Authz | None", permission: str, flow_col: str
) -> tuple[str, dict[str, object]]:
    """For rows that carry a flow id (runs, widgets, proposals, suites, ...)."""
    return _scoped(
        authz,
        permission,
        f"{flow_col} IN (SELECT authz_f.id FROM flows authz_f"
        f" WHERE authz_f.folder_id IN ({_IN_PROJECTS}))",
    )


def project_filter(
    authz: "Authz | None", permission: str, project_col: str
) -> tuple[str, dict[str, object]]:
    """For rows that carry a project id (projects: `id`; folders: `project_id`)."""
    return _scoped(authz, permission, f"{project_col} = ANY(CAST(:authz_project_ids AS uuid[]))")


def require_on(authz: "Authz | None", permission: str, ref: "ResourceRef") -> None:
    """A handler's body-target check (R8). A no-op without a principal."""
    if authz is not None:
        authz.require(permission, ref)


async def resolve_ref(conn: AsyncConnection, type_name: str, resource_id: str) -> "ResourceRef":
    """The `ResourceRef` for a flow, folder, run or project named in a request
    body, looked up on the handler's own connection. A missing id or an
    unfiled flow resolves with no project, which `Authz.can_on` passes only
    for workspace-wide holders."""
    assert type_name in {"flow", "folder", "run", "project"}, type_name
    rtype = RESOURCE_TYPES[type_name]
    assert rtype.project_sql is not None
    try:
        uuid.UUID(str(resource_id))
    except ValueError:
        return ResourceRef(type_name, str(resource_id), None)
    row = (await conn.execute(text(rtype.project_sql), {"id": str(resource_id)})).first()
    project = str(row.project_id) if row is not None and row.project_id else None
    return ResourceRef(type_name, str(resource_id), project)


def current_authz(request: Request, ctx: WorkspaceContext) -> Authz:
    """The `Authz` that `require_workspace` (or the `/v1` key gate) parked on
    the request for `ctx`. Missing means the request skipped the gate that
    resolves grants: refused, never recomputed from a guess."""
    authz = getattr(request.state, "authz", None)
    if isinstance(authz, Authz) and authz.ctx == ctx:
        return authz
    raise ApiError(403, "forbidden", "Access could not be resolved for this request")


async def _authz_dependency(
    request: Request, ctx: Annotated[WorkspaceContext, Depends(require_workspace)]
) -> Authz:
    return current_authz(request, ctx)


#: A studio handler's `Authz`, for rules finer than its route row.
AuthzDep = Annotated[Authz, Depends(_authz_dependency)]
#: The same, typed for a handler `/v1` also calls directly, passing `None`
#: when key auth is off (injected mode).
MaybeAuthzDep = Annotated[Authz | None, Depends(_authz_dependency)]


def key_is_wildcard(auth: ApiKeyAuth) -> bool:
    """Whether a key *declares* the `admin` scope. `/v1/mcp` refuses such keys
    whatever they resolve to: the rule is about what was minted."""
    return auth.declared_admin
