"""Flow tools: read, build (drafts only), validate, test, run, and publish.

Every write here lands in the **draft** and in Draft history, so it can be
undone and nothing goes live until someone publishes (rule 4). `flows_publish`
exists but needs `write:flows`, which the "Claude / MCP" key preset leaves off.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from tamtree_server.flows.drafts_api import DraftRevisionPage
from tamtree_server.mcp.registry import Params, mcp_tool
from tamtree_server.v1.api import FlowOut, FlowPage, FlowPublishOut
from tamtree_server.v1.authoring import (
    FlowDraftOut,
    FlowValidateIn,
    FlowValidateOut,
    NodePatchIn,
    NodePatchOut,
    TemplateInstallIn,
    TemplateInstallOut,
    TestRunIn,
    TestRunOut,
)


class FlowsListIn(BaseModel):
    limit: int = Field(default=50, ge=1, le=200)
    cursor: str | None = None


@mcp_tool(
    "flows_list",
    route=("GET", "/v1/flows"),
    scope="read:workspace",
    input=FlowsListIn,
    output=FlowPage,
    read_only=True,
)
def flows_list(args: FlowsListIn) -> Params:
    """The workspace's flows: id, name, type and live version (0 = never
    published). Page with `cursor`."""
    return args


class FlowIdIn(BaseModel):
    flow_id: str


@mcp_tool(
    "flows_get",
    route=("GET", "/v1/flows/{flow_id}/draft"),
    scope="read:workspace",
    input=FlowIdIn,
    output=FlowDraftOut,
    read_only=True,
)
def flows_get(args: FlowIdIn) -> Params:
    """A flow's draft definition, the draft `revision_id` it is at (pass it as
    `base_revision_id` when you edit), and the live version number."""
    return args


class DraftHistoryIn(BaseModel):
    flow_id: str
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = None


@mcp_tool(
    "flows_draft_history",
    route=("GET", "/v1/flows/{flow_id}/drafts"),
    scope="read:workspace",
    input=DraftHistoryIn,
    output=DraftRevisionPage,
    read_only=True,
)
def flows_draft_history(args: DraftHistoryIn) -> Params:
    """The draft's saved revisions, newest first, with who saved each and
    which were published. Restore one with `flows_restore_draft`."""
    return args


@mcp_tool(
    "flows_validate",
    route=("POST", "/v1/flows/validate"),
    scope="draft:flows",
    input=FlowValidateIn,
    output=FlowValidateOut,
    read_only=True,
)
def flows_validate(args: FlowValidateIn) -> Params:
    """Check a whole flow definition the way a save would, without saving.
    Each issue names the node and field to fix. Validate before every save."""
    return args


class CreateDraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    definition: dict[str, Any] = Field(description="A complete FlowDefinition.")


@mcp_tool(
    "flows_create_draft",
    route=("POST", "/v1/flows"),
    scope="draft:flows",
    input=CreateDraftIn,
    output=FlowOut,
    read_only=False,
)
def flows_create_draft(args: CreateDraftIn) -> Params:
    """Create a new flow as a draft. Nothing is published; a person publishes
    it in the studio once it is tested."""
    return {"name": args.name, "definition": args.definition, "publish": False}


class UpdateDraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flow_id: str
    base_revision_id: str | None = Field(
        description="The `revision_id` from `flows_get`; a stale one is refused."
    )
    definition: dict[str, Any] | None = Field(
        default=None, description="A complete replacement FlowDefinition."
    )
    name: str | None = None


@mcp_tool(
    "flows_update_draft",
    route=("PUT", "/v1/flows/{flow_id}"),
    scope="draft:flows",
    input=UpdateDraftIn,
    output=FlowOut,
    read_only=False,
    idempotent=True,
)
def flows_update_draft(args: UpdateDraftIn) -> Params:
    """Replace a flow's whole draft (and/or rename it). For a change to one
    node of an existing flow use `flows_update_node` instead — re-sending a
    large definition risks corrupting nodes you did not mean to touch."""
    return args


class UpdateNodeIn(NodePatchIn):
    flow_id: str
    node_id: str


@mcp_tool(
    "flows_update_node",
    route=("PATCH", "/v1/flows/{flow_id}/nodes/{node_id}"),
    scope="draft:flows",
    input=UpdateNodeIn,
    output=NodePatchOut,
    read_only=False,
)
def flows_update_node(args: UpdateNodeIn) -> Params:
    """Change one node of a flow's draft: `params_patch` merges into its params
    (objects merge key by key, `null` removes a key), plus optional `settings`,
    `credentials` (slot -> credential id) and `note`. The whole flow is
    validated and the edit is recorded in Draft history."""
    return args


class RestoreDraftIn(BaseModel):
    flow_id: str
    revision_id: str


@mcp_tool(
    "flows_restore_draft",
    route=("POST", "/v1/flows/{flow_id}/drafts/{revision_id}/restore"),
    scope="draft:flows",
    input=RestoreDraftIn,
    output=FlowOut,
    read_only=False,
)
def flows_restore_draft(args: RestoreDraftIn) -> Params:
    """Put an earlier draft revision back. The restore is itself a revision,
    so it can be undone too."""
    return args


@mcp_tool(
    "templates_install",
    route=("POST", "/v1/templates/install"),
    scope="draft:flows",
    input=TemplateInstallIn,
    output=TemplateInstallOut,
    read_only=False,
)
def templates_install(args: TemplateInstallIn) -> Params:
    """Install a template; its flows land as drafts. Bind every credential
    slot to an existing credential with `bindings: {slot: credential_id}` and
    every model slot with `models: {slot: profile_id}`. If a credential slot
    has nothing to bind, nothing is installed (`installed: false`) and each
    such slot comes back with a studio link: give the links to the person,
    then call again with the new credential ids."""
    return args


class TestRunToolIn(TestRunIn):
    flow_id: str


@mcp_tool(
    "flows_test_run",
    route=("POST", "/v1/flows/{flow_id}/test-run"),
    scope="run:flow",
    input=TestRunToolIn,
    output=TestRunOut,
    read_only=False,
    open_world=True,
)
def flows_test_run(args: TestRunToolIn) -> Params:
    """Test-run the **draft**. A dry run by default: uploads, posts, HTTP
    writes and cloud renders build their request and skip the call unless
    named in `allow_side_effects`. `stop_after` ends the run at a step;
    `source_run_id` reuses an earlier run's outputs for steps that do not run.
    Returns the run id at once — follow it with `runs_get` / `runs_steps`."""
    return args


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flow_id: str
    input: dict[str, Any] | None = Field(
        default=None, description="The trigger payload, e.g. {topic, description}."
    )
    metadata: dict[str, str] | None = None


class RunStartedOut(BaseModel):
    run_id: str
    status: str


def _run_started(detail: dict[str, Any]) -> RunStartedOut:
    """`POST /v1/flows/{id}/run` answers the run and its steps; the tool, the run."""
    return RunStartedOut(run_id=detail["run"]["id"], status=detail["run"]["status"])


@mcp_tool(
    "flows_run",
    route=("POST", "/v1/flows/{flow_id}/run"),
    scope="run:flow",
    input=RunIn,
    output=RunStartedOut,
    read_only=False,
    open_world=True,
    result=_run_started,
)
def flows_run(args: RunIn) -> Params:
    """Start a run of the flow's **published** version (it costs what the flow
    costs). Returns the run id at once; a run can take minutes and wait days on
    an approval — follow it with `runs_get` and `approvals_list`."""
    return {"flow_id": args.flow_id, "input": args.input, "metadata": args.metadata, "wait": False}


class PublishIn(BaseModel):
    flow_id: str
    note: str | None = Field(default=None, max_length=2000)


@mcp_tool(
    "flows_publish",
    route=("POST", "/v1/flows/{flow_id}/publish"),
    scope="write:flows",
    input=PublishIn,
    output=FlowPublishOut,
    read_only=False,
    open_world=True,
)
def flows_publish(args: PublishIn) -> Params:
    """Publish the draft as the new live version, through the workspace's
    promotion gate. Scheduled and triggered runs use it from then on."""
    return args
